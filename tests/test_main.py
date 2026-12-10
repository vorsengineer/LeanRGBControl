"""The command line lists and applies to the lights that discovery finds."""
from copy import deepcopy

import pytest

from leanrgbcontrol import __main__ as cli
from leanrgbcontrol import __version__, discovery, engine


class StubLight:
    needs_keepalive = False

    def __init__(self, key, label, subtitle, name=None, fail_on=()):
        self.key = key
        self.label = label
        self.subtitle = subtitle
        self.name = name or label
        self.fail_on = fail_on
        self.calls = []

    def _record(self, call):
        self.calls.append(call)
        if call in self.fail_on:
            raise RuntimeError(f"{call} broke")

    def set_color(self, rgb):
        self._record("set_color")

    def keepalive(self):
        self._record("keepalive")

    def release(self):
        self._record("release")

    def close(self):
        self._record("close")


def _lnp(**kw):
    return StubLight("lnp", "Lighting Node PRO", "Controller · 2 channels", **kw)


def _cfg(**changes):
    cfg = deepcopy(engine.DEFAULT_CONFIG)
    cfg.update(changes)
    return cfg


def test_list_prints_key_label_subtitle(monkeypatch, capsys):
    cfg = _cfg()
    seen = []
    monkeypatch.setattr(engine, "load_config", lambda: cfg)
    monkeypatch.setattr(discovery, "find_lights", lambda settings: seen.append(settings) or [_lnp()])

    assert cli.main(["list"]) == 0

    assert capsys.readouterr().out.splitlines() == [f"{'lnp':12} Lighting Node PRO  (Controller · 2 channels)"]
    assert seen == [cfg]


def test_apply_once_sets_then_closes_each_light(monkeypatch, capsys):
    light = _lnp()
    cfg = _cfg(color="FF2000", brightness=50)
    seen = []
    monkeypatch.setattr(discovery, "find_lights", lambda settings: seen.append(settings) or [light])

    assert cli.apply_once(cfg) is True

    assert capsys.readouterr().out.splitlines() == ["Lighting Node PRO: #7F1000"]
    assert light.calls == ["set_color", "close"]
    assert seen == [cfg]


def test_apply_once_releases_then_closes_in_onboard_mode(monkeypatch, capsys):
    light = _lnp()
    monkeypatch.setattr(discovery, "find_lights", lambda settings: [light])

    assert cli.apply_once(_cfg(mode="onboard")) is True

    assert capsys.readouterr().out.splitlines() == ["Lighting Node PRO: onboard effects"]
    assert light.calls == ["release", "close"]


def test_apply_once_closes_a_light_whose_set_color_failed(monkeypatch, capsys):
    light = _lnp(fail_on=("set_color", "close"))
    monkeypatch.setattr(discovery, "find_lights", lambda settings: [light])

    assert cli.apply_once(_cfg()) is False

    assert capsys.readouterr().out.splitlines() == ["Lighting Node PRO: FAILED (set_color broke)"]
    assert light.calls == ["set_color", "close"]


def test_apply_once_close_failure_keeps_a_success(monkeypatch, capsys):
    light = _lnp(fail_on=("close",))
    monkeypatch.setattr(discovery, "find_lights", lambda settings: [light])

    assert cli.apply_once(_cfg(color="004DFF")) is True

    assert capsys.readouterr().out.splitlines() == ["Lighting Node PRO: #004DFF"]
    assert light.calls == ["set_color", "close"]


def test_apply_once_reports_no_devices(monkeypatch, capsys):
    slept = []
    monkeypatch.setattr(cli.time, "sleep", slept.append)
    monkeypatch.setattr(discovery, "find_lights", lambda settings: [])

    assert cli.apply_once(_cfg()) is False

    assert capsys.readouterr().out.splitlines() == ["No supported devices found."]
    assert slept == [2]


def test_version_names_the_app(capsys):
    with pytest.raises(SystemExit) as exit_info:
        cli.main(["--version"])
    assert exit_info.value.code == 0
    assert capsys.readouterr().out == f"LeanRGBControl {__version__}\n"


def test_the_version_is_1_0_0(capsys):
    assert __version__ == "1.0.0"
    with pytest.raises(SystemExit):
        cli.main(["--version"])
    assert capsys.readouterr().out == "LeanRGBControl 1.0.0\n"


class _NoEngine:
    def __init__(self, *args, **kwargs):
        raise AssertionError("engine built on a refusal")


@pytest.mark.parametrize("kind", ["SECOND", "UNSURE"])
def test_hold_refuses_while_another_copy_runs(monkeypatch, capsys, kind):
    answer = getattr(cli.winutil, kind)
    monkeypatch.setattr(cli.winutil, "single_instance", lambda on_show: (answer, False))
    monkeypatch.setattr(cli.eng, "setup_file_logging", _no_log_setup)      # a refused hold opens no log
    monkeypatch.setattr(cli.eng, "Engine", _NoEngine)
    assert cli.main(["hold"]) == 1
    assert capsys.readouterr().err == cli.winutil.refusal_text(answer, hold=True) + "\n"
    if kind == "SECOND":
        assert cli.winutil.refusal_text(answer, hold=True) == "LeanRGBControl is already running. Stop it first."


def test_hold_runs_when_first(monkeypatch):
    asked, events = [], []

    class FakeEngine:
        def __init__(self, on_status):
            events.append("built")

        def start(self, cfg):
            events.append("started")

        def stop(self):
            events.append("stopped")

    def interrupt(seconds):
        raise KeyboardInterrupt

    monkeypatch.setattr(cli.winutil, "single_instance", lambda on_show: asked.append(on_show) or (cli.winutil.FIRST, False))
    monkeypatch.setattr(cli.eng, "setup_file_logging", lambda: events.append("log"))
    monkeypatch.setattr(cli.eng, "Engine", FakeEngine)
    monkeypatch.setattr(cli.time, "sleep", interrupt)
    assert cli.main(["hold"]) == 0
    assert asked == [None]
    assert events == ["log", "built", "started", "stopped"]              # the log only once it is the only copy


# A tray start that fails must not vanish: started without a console, nothing else would show it.

def _no_log_setup():
    raise AssertionError("main set up the log for a tray start; the window does that once it is the only copy")


def _tray(monkeypatch, run, log_file, box=None):
    """main(["tray"]) with ui.run replaced by `run`; `log_file` is the log this run writes, or None."""
    from leanrgbcontrol import ui
    boxes = []
    monkeypatch.setattr(cli.winutil, "message_box", box or (lambda title, text, **kwargs: boxes.append((title, text))))
    monkeypatch.setattr(cli.eng, "setup_file_logging", _no_log_setup)
    monkeypatch.setattr(cli.eng, "active_log_file", lambda: log_file)
    monkeypatch.setattr(ui, "run", run)
    return boxes


def test_a_tray_start_passes_on_the_result_and_shows_no_box(monkeypatch, tmp_path):
    shown = []
    boxes = _tray(monkeypatch, lambda show: shown.append(show) or 0, tmp_path / "app.log")
    assert cli.main(["tray", "--show"]) == 0
    assert cli.main(["tray"]) == 0
    assert shown == [True, False]
    assert boxes == []


def test_a_tray_start_that_fails_is_shown_and_logged(monkeypatch, caplog, tmp_path):
    def broken(show):
        raise PermissionError(13, "Permission denied")

    log_file = tmp_path / "LeanRGBControl.log"
    boxes = _tray(monkeypatch, broken, log_file)
    with caplog.at_level("ERROR"):
        assert cli.main(["tray"]) == 1
    assert len(boxes) == 1
    title, text = boxes[0]
    assert title == "LeanRGBControl"
    assert "LeanRGBControl stopped because of an error." in text
    assert "PermissionError" in text and "Permission denied" in text
    assert str(log_file) in text
    errors = [r for r in caplog.records if r.levelname == "ERROR" and r.exc_info]
    assert len(errors) == 1 and errors[0].exc_info[0] is PermissionError


def test_a_tray_error_without_a_log_file_names_no_log(monkeypatch, tmp_path):
    def broken(show):
        raise RuntimeError("no display")

    boxes = _tray(monkeypatch, broken, None)                # this run has set up no log
    assert cli.main(["tray"]) == 1
    assert "RuntimeError: no display" in boxes[0][1]
    assert "log" not in boxes[0][1].lower()


def test_a_box_that_cannot_be_shown_does_not_hide_the_failure(monkeypatch, tmp_path):
    def broken(show):
        raise RuntimeError("no display")

    def no_box(title, text, **kwargs):
        raise OSError("no desktop")

    _tray(monkeypatch, broken, tmp_path / "app.log", box=no_box)
    assert cli.main(["tray"]) == 1


def test_the_other_commands_show_no_box_on_an_error(monkeypatch, tmp_path):
    boxes = _tray(monkeypatch, lambda show: 0, tmp_path / "app.log")

    def broken(cfg):
        raise RuntimeError("usb")

    monkeypatch.setattr(discovery, "find_lights", broken)
    with pytest.raises(RuntimeError):
        cli.main(["list"])
    assert boxes == []
