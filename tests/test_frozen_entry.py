"""The two entries of the Windows release: the windowed program and the command-line program.

main_window is what LeanRGBControl.exe runs, main_console what LeanRGBControl-cli.exe runs; both
end in main for what they let through. Every test runs under the suite's blocks (no device, no
registry, no real instance or command name, no real message box) and with the message box, the
device search, the engine and the settings replaced by fakes here.
"""
import importlib.util
import logging
import sys
import tkinter
from copy import deepcopy

import pytest

from leanrgbcontrol import __main__ as cli
from leanrgbcontrol import discovery, engine, instance, names, winutil

UNKNOWN = "LeanRGBControl was started with a command it does not know. See README.txt."
CONSOLE_ONLY = "This command runs in LeanRGBControl-cli.exe, in the same folder."
TRAY_IN_CONSOLE = "Use LeanRGBControl.exe for the tray app."
VERSION = "LeanRGBControl 1.0.0"


def _refused(what):
    def refused(*args, **kwargs):
        raise AssertionError(f"{what} was called")
    return refused


@pytest.fixture(autouse=True)
def boxes(monkeypatch):
    """A recorder for the message box; the device search, the engine, the settings, the log,
    the tray and Start with Windows refuse unless a test puts its own fake in."""
    shown = []
    monkeypatch.setattr(winutil, "message_box", lambda title, text, **kwargs: shown.append((title, text)))
    monkeypatch.setattr(discovery, "find_lights", _refused("find_lights"))
    monkeypatch.setattr(engine, "Engine", _refused("Engine"))
    monkeypatch.setattr(engine, "load_config", _refused("load_config"))
    monkeypatch.setattr(engine, "save_config", _refused("save_config"))
    monkeypatch.setattr(engine, "setup_file_logging", _refused("setup_file_logging"))
    monkeypatch.setattr(cli, "run_tray", _refused("run_tray"))
    monkeypatch.setattr(winutil, "set_autostart", _refused("set_autostart"))
    return shown


@pytest.fixture(autouse=True)
def command_handles(monkeypatch):
    """A fresh list for the handles of the command name; closed after the test."""
    handles = []
    monkeypatch.setattr(cli, "_command_handles", handles)
    yield handles
    for handle in handles:
        instance.close(handle)


def _command_name_is_free():
    kind, handle = instance.create_mutex(names.COMMAND_MUTEX)
    if handle:
        instance.close(handle)
    return kind == instance.MADE


def _settings(monkeypatch):
    cfg = deepcopy(engine.DEFAULT_CONFIG)
    monkeypatch.setattr(engine, "load_config", lambda: cfg)
    return cfg


# The windowed program

@pytest.mark.parametrize("argv, show", [([], True), (["tray"], False), (["tray", "--show"], True)])
def test_window_entry_without_arguments_opens_the_window(monkeypatch, boxes, argv, show):
    started = []
    monkeypatch.setattr(cli, "run_tray", lambda s: started.append(s) or 0)
    assert cli.main_window(argv) == 0
    assert started == [show]
    assert boxes == []


@pytest.mark.parametrize("argv", [["list"], ["set", "004DFF"], ["release"], ["hold"], ["apply"]])
def test_window_entry_refuses_console_commands_holding_only_the_command_name(boxes, command_handles, argv):
    assert cli.main_window(argv) == 2
    assert boxes == [("LeanRGBControl", CONSOLE_ONLY)]
    assert len(command_handles) == 1                    # held by the entry, for the life of the process
    assert not _command_name_is_free()


def test_window_entry_shows_the_version_in_a_box(boxes, capsys):
    assert cli.main_window(["--version"]) == 0
    assert boxes == [("LeanRGBControl", VERSION)]
    assert capsys.readouterr() == ("", "")


def _icon_recorder(monkeypatch):
    """The message box replaced by one that records (text, icon); no icon given counts as 0x30."""
    icons = []
    monkeypatch.setattr(winutil, "message_box",
                        lambda title, text, **kwargs: icons.append((text, kwargs.get("icon", 0x30))))
    return icons


def test_window_entry_shows_the_version_with_the_information_icon(monkeypatch):
    icons = _icon_recorder(monkeypatch)
    assert cli.main_window(["--version"]) == 0
    assert icons == [(VERSION, winutil.MB_ICONINFORMATION)]


@pytest.mark.parametrize("argv, text", [(["list"], CONSOLE_ONLY), (["--bogus"], UNKNOWN), (["-h"], UNKNOWN)])
def test_window_entry_refusals_keep_the_warning_icon(monkeypatch, argv, text):
    icons = _icon_recorder(monkeypatch)
    assert cli.main_window(argv) == 2
    assert icons == [(text, 0x30)]


def test_window_entry_autostart_error_keeps_the_warning_icon(monkeypatch):
    icons = _icon_recorder(monkeypatch)

    def no_way(enabled):
        raise RuntimeError("no way")

    monkeypatch.setattr(winutil, "set_autostart", no_way)
    assert cli.main_window(["autostart", "on"]) == 1
    assert icons == [("no way", 0x30)]


# Every start of either program holds the command name, so that a box waiting for a click counts
# as running for setup.

@pytest.mark.parametrize("argv", [["--version"], ["list"], ["--bogus"], ["-h"], ["frobnicate"]])
def test_window_entry_holds_the_command_name_while_its_box_is_open(monkeypatch, command_handles, argv):
    free_while_open = []
    monkeypatch.setattr(winutil, "message_box",
                        lambda title, text, **kwargs: free_while_open.append(_command_name_is_free()))
    cli.main_window(argv)
    assert free_while_open == [False]
    assert len(command_handles) == 1


def test_window_entry_holds_the_command_name_while_an_autostart_error_box_is_open(monkeypatch, command_handles):
    free_while_open = []
    monkeypatch.setattr(winutil, "message_box",
                        lambda title, text, **kwargs: free_while_open.append(_command_name_is_free()))

    def no_way(enabled):
        raise RuntimeError("no way")

    monkeypatch.setattr(winutil, "set_autostart", no_way)
    assert cli.main_window(["autostart", "on"]) == 1
    assert free_while_open == [False]


def test_window_entry_holds_the_command_name_once_for_the_tray(monkeypatch, command_handles):
    free_while_running = []
    monkeypatch.setattr(cli, "run_tray", lambda show: free_while_running.append(_command_name_is_free()) or 0)
    assert cli.main_window([]) == 0
    assert free_while_running == [False]
    assert len(command_handles) == 1


@pytest.mark.parametrize("entry", ["main_window", "main_console"])
def test_an_entry_runs_on_when_the_command_name_cannot_be_made(monkeypatch, boxes, capsys, command_handles, entry):
    monkeypatch.setattr(instance, "hold_mutex", lambda name: None)
    if entry == "main_window":
        assert cli.main_window(["--version"]) == 0
        assert boxes == [("LeanRGBControl", VERSION)]
    else:
        assert cli.main_console([]) == 0
        assert capsys.readouterr().out.startswith("usage:")
    assert command_handles == []


class _LookingStream:
    """A stand-in for sys.stdout that records, on each write, whether the command name is free."""

    def __init__(self):
        self.text, self.free = "", []

    def write(self, text):
        self.free.append(_command_name_is_free())
        self.text += text
        return len(text)

    def flush(self):
        pass


@pytest.mark.parametrize("argv", [["--version"], []])
def test_console_entry_holds_the_command_name_while_it_prints(monkeypatch, command_handles, argv):
    out = _LookingStream()
    monkeypatch.setattr(sys, "stdout", out)
    if argv == ["--version"]:
        with pytest.raises(SystemExit) as exit_info:
            cli.main_console(argv)
        assert exit_info.value.code == 0
        assert out.text == VERSION + "\n"
    else:
        assert cli.main_console(argv) == 0
        assert out.text.startswith("usage:")
    assert out.free and not any(out.free)
    assert len(command_handles) == 1


# The windowed program as it really starts: no console, so sys.stdout and sys.stderr are None.

@pytest.mark.parametrize("argv, code, text", [
    (["--version"], 0, VERSION),
    (["-h"], 2, UNKNOWN),
    (["--bogus"], 2, UNKNOWN),
    (["list"], 2, CONSOLE_ONLY),
    (["--self-check"], 0, None),
])
def test_window_entry_without_console_streams(monkeypatch, boxes, argv, code, text):
    monkeypatch.setattr(sys, "stdout", None)
    monkeypatch.setattr(sys, "stderr", None)
    assert cli.main_window(argv) == code
    assert boxes == ([] if text is None else [("LeanRGBControl", text)])
    assert sys.stdout is None and sys.stderr is None


@pytest.mark.parametrize("argv, text", [
    (["-v", "list"], CONSOLE_ONLY),
    (["-h"], UNKNOWN),
    (["--bogus"], UNKNOWN),
    (["frobnicate"], UNKNOWN),
])
def test_window_entry_goes_by_the_parsed_command(boxes, capsys, argv, text):
    assert cli.main_window(argv) == 2
    assert boxes == [("LeanRGBControl", text)]
    assert capsys.readouterr() == ("", "")


# The command-line program

@pytest.mark.parametrize("argv", [["tray"], ["tray", "--show"]])
def test_console_entry_refuses_tray(capsys, argv):
    assert cli.main_console(argv) == 2
    assert capsys.readouterr().err == TRAY_IN_CONSOLE + "\n"


@pytest.mark.parametrize("argv", [["list"], ["set", "004DFF"], ["release"], ["apply"]])
def test_console_entry_passes_commands_to_main(monkeypatch, argv):
    got = []
    monkeypatch.setattr(cli, "main", lambda args: got.append(args) or 0)
    assert cli.main_console(list(argv)) == 0
    assert got == [argv]


def test_console_entry_without_arguments_prints_help_drives_nothing_and_holds_the_command_name(
        boxes, command_handles, capsys):
    assert cli.main_console([]) == 0
    assert capsys.readouterr().out.startswith("usage:")
    assert boxes == []
    assert len(command_handles) == 1                    # the entry's, for the life of the process


@pytest.mark.parametrize("entry", ["main_console", "main"])
def test_apply_applies_once(monkeypatch, entry):
    cfg = _settings(monkeypatch)
    calls = []
    monkeypatch.setattr(cli, "apply_once", lambda settings, retries=1: calls.append((settings, retries)) or True)
    assert getattr(cli, entry)(["apply"]) == 0
    assert calls == [(cfg, 1)]


def test_source_without_arguments_still_applies_once(monkeypatch):
    cfg = _settings(monkeypatch)
    calls = []
    monkeypatch.setattr(cli, "apply_once", lambda settings, retries=1: calls.append((settings, retries)) or True)
    assert cli.main([]) == 0
    assert calls == [(cfg, 1)]


def test_no_stream_handler_without_stderr(monkeypatch):
    _settings(monkeypatch)
    monkeypatch.setattr(discovery, "find_lights", lambda settings: [])
    root = logging.getLogger()
    saved, level = root.handlers[:], root.level
    root.handlers.clear()                  # pytest's own handlers would make basicConfig do nothing
    try:
        monkeypatch.setattr(sys, "stderr", None)
        assert cli.main(["list"]) == 0
        assert root.handlers == []
    finally:
        for handler in root.handlers[:]:
            root.removeHandler(handler)
        root.handlers[:] = saved
        root.setLevel(level)


# Start with Windows from the command line

@pytest.mark.parametrize("entry", ["main", "main_console", "main_window"])
@pytest.mark.parametrize("state, enabled", [("on", True), ("off", False)])
def test_autostart_command_writes_and_deletes_and_only_the_entries_hold_the_command_name(
        monkeypatch, boxes, command_handles, entry, state, enabled):
    written = []
    monkeypatch.setattr(winutil, "set_autostart", written.append)
    assert getattr(cli, entry)(["autostart", state]) == 0
    assert written == [enabled]
    assert boxes == []
    if entry == "main":                                 # from source: autostart takes no command name
        assert command_handles == []
        assert _command_name_is_free()
    else:
        assert len(command_handles) == 1


@pytest.mark.parametrize("entry", ["main", "main_console", "main_window"])
def test_autostart_command_failure_is_reported(monkeypatch, boxes, capsys, entry):
    def no_way(enabled):
        raise RuntimeError("no way")

    monkeypatch.setattr(winutil, "set_autostart", no_way)
    assert getattr(cli, entry)(["autostart", "on"]) == 1
    if entry == "main_window":
        assert boxes == [("LeanRGBControl", "no way")]
        assert capsys.readouterr().err == ""
    else:
        assert boxes == []
        assert capsys.readouterr().err == "no way\n"


# The name running commands hold, which setup reads

@pytest.mark.parametrize("argv", [["list"], ["set", "004DFF"], ["release"], ["apply"], ["hold"]])
def test_console_commands_hold_the_command_name(monkeypatch, command_handles, argv):
    _settings(monkeypatch)
    seen = []

    def look():
        seen.append(instance.create_mutex(names.COMMAND_MUTEX))

    class FakeEngine:
        def __init__(self, on_status):
            pass

        def start(self, cfg):
            look()

        def stop(self):
            pass

    def interrupt(seconds):
        raise KeyboardInterrupt

    monkeypatch.setattr(discovery, "find_lights", lambda settings: look() or [])
    monkeypatch.setattr(engine, "save_config", lambda cfg: None)
    monkeypatch.setattr(engine, "setup_file_logging", lambda: None)
    monkeypatch.setattr(engine, "Engine", FakeEngine)
    monkeypatch.setattr(winutil, "single_instance", lambda on_show: (winutil.FIRST, False))
    monkeypatch.setattr(cli.time, "sleep", interrupt if argv == ["hold"] else (lambda seconds: None))
    cli.main_console(argv)
    assert seen and all(answer == (instance.EXISTS, None) for answer in seen)
    assert len(command_handles) == 1


def test_a_second_command_is_not_refused(monkeypatch):
    _settings(monkeypatch)
    searched = []
    monkeypatch.setattr(discovery, "find_lights", lambda settings: searched.append(settings) or [])
    kind, mine = instance.create_mutex(names.COMMAND_MUTEX)
    assert kind == instance.MADE
    try:
        assert cli.main_console(["list"]) == 0
    finally:
        instance.close(mine)
    assert len(searched) == 1


@pytest.mark.parametrize("argv", [["--version"], [], ["autostart", "on"], ["--self-check"]])
def test_console_entry_holds_the_command_name_also_for_version_help_and_autostart(monkeypatch, command_handles, argv):
    monkeypatch.setattr(winutil, "set_autostart", lambda enabled: None)
    if argv == ["--version"]:
        with pytest.raises(SystemExit) as exit_info:
            cli.main_console(argv)
        assert exit_info.value.code == 0
    else:
        assert cli.main_console(argv) == 0
    assert not _command_name_is_free()
    assert len(command_handles) == 1


@pytest.mark.parametrize("argv", [["--version"], ["autostart", "on"], ["--self-check"]])
def test_from_source_version_autostart_and_self_check_take_no_command_name(monkeypatch, command_handles, argv):
    monkeypatch.setattr(winutil, "set_autostart", lambda enabled: None)
    if argv == ["--version"]:
        with pytest.raises(SystemExit) as exit_info:
            cli.main(argv)
        assert exit_info.value.code == 0
    else:
        assert cli.main(argv) == 0
    assert _command_name_is_free()
    assert command_handles == []


# The self-check, which the build runs on each built program

UNFROZEN_CHECKS = ["ui", "tcl", "tk library", "imagingtk", "hid", "pystray on disk"]
TOOLS = ("onboard", "storetrial")


def _lines(capsys):
    return capsys.readouterr().out.splitlines()


def _frozen(monkeypatch, tool_found=None):
    """sys.frozen set; find_spec finds the tool `tool_found` only (None: neither tool)."""
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    original = importlib.util.find_spec
    tools = {f"{cli.__package__}.{tool}": tool for tool in TOOLS}

    def find_spec(name, package=None):
        if name in tools:
            return original(name) if tools[name] == tool_found else None
        return original(name, package)

    monkeypatch.setattr(importlib.util, "find_spec", find_spec)


def test_self_check_touches_nothing(monkeypatch, capsys):
    for module, call in ((engine, "save_config"), (engine, "setup_file_logging"),
                         (instance, "create_mutex"), (instance, "hold_mutex")):
        monkeypatch.setattr(module, call, _refused(call))
    folder = engine._data_folder()
    assert not folder.exists()                          # the suite's private app folder, not yet made
    handlers = logging.getLogger().handlers[:]
    assert cli.main(["--self-check"]) == 0
    lines = _lines(capsys)
    assert lines and all(line.startswith("ok") for line in lines), lines
    assert not folder.exists()
    assert logging.getLogger().handlers == handlers
    assert tkinter._default_root is None


def test_self_check_survives_a_broken_import(monkeypatch, capsys):
    import leanrgbcontrol.ui  # noqa: F401  (loaded before hid is broken, so only hid fails)
    monkeypatch.setitem(sys.modules, "hid", None)
    assert cli.main(["--self-check"]) == 1
    failed = [line for line in _lines(capsys) if not line.startswith("ok")]
    assert len(failed) == 1
    assert failed[0].startswith("FAIL hid: ModuleNotFoundError")


@pytest.mark.parametrize("tool", TOOLS)
def test_self_check_finds_the_tools_when_frozen(monkeypatch, capsys, tool):
    _frozen(monkeypatch, tool_found=tool)
    monkeypatch.setattr(sys, "dont_write_bytecode", True)
    assert cli.main(["--self-check"]) == 1
    failed = [line for line in _lines(capsys) if not line.startswith("ok")]
    assert len(failed) == 1
    assert failed[0].startswith("FAIL no tools:") and f"{cli.__package__}.{tool}" in failed[0]


def test_self_check_judges_bytecode_only_when_frozen(monkeypatch, capsys):
    monkeypatch.setattr(sys, "dont_write_bytecode", False)
    assert cli.main(["--self-check"]) == 0
    assert _lines(capsys) == [f"ok   {name}" for name in UNFROZEN_CHECKS]
    _frozen(monkeypatch)
    assert cli.main(["--self-check"]) == 1
    failed = [line for line in _lines(capsys) if not line.startswith("ok")]
    assert len(failed) == 1 and failed[0].startswith("FAIL no bytecode")


def test_window_self_check_reports_by_exit_code_only(monkeypatch, boxes, capsys):
    assert cli.main_window(["--self-check"]) == 0
    assert boxes == []
    assert capsys.readouterr() == ("", "")
    monkeypatch.setitem(sys.modules, "hid", None)
    assert cli.main_window(["--self-check"]) == 1
    assert boxes == []
    assert capsys.readouterr() == ("", "")


def test_console_self_check_prints_one_line_per_check_and_the_entry_holds_the_command_name(command_handles, capsys):
    assert cli.main_console(["--self-check"]) == 0
    assert _lines(capsys) == [f"ok   {name}" for name in UNFROZEN_CHECKS]
    assert len(command_handles) == 1                    # the entry's; the self-check itself takes none
