"""Settings window and tray menu, built hidden; no device, file, dialog or scheduler is touched."""
import copy
import itertools
import logging
import tkinter as tk

import pytest

from leanrgbcontrol import presets, ui

BASE = {"color": "FF2000", "sync": True, "brightness": 100, "mode": "colour",
        "devices": {"k100air": {"color": "FF2000", "brightness": 100}, "lt100": {"color": "FF2000", "brightness": 100}},
        "presets": {"Night red": "FF2000", "Work blue": "004DFF"}, "active_preset": "Night red"}
DEVS = [("k100air", "K100 RGB AIR", "Keyboard · USB"), ("lt100", "iCUE LT100 Smart Lighting Tower", "Controller · 1 channel")]
DESK = {"color": "FF2000", "sync": False, "brightness": 100,
        "devices": {"k100air": {"color": "FF2000", "brightness": 100}, "lt100": {"color": "004DFF", "brightness": 30}}}


class FakeEngine:
    def __init__(self, devices, on_status=None, storable=(), cable=(), keyboards=()):
        self.devices = devices
        self.applied = []
        self.can_store = set(storable)  # what storable() reports; a test may change it
        self.cable = set(cable)         # what cable_only() reports
        self.keyboards = set(keyboards)  # what keyboard_keys() reports
        self.store_requests = []        # (key, rainbow) per request_store call
        self.store_kwargs = []          # the other keyword arguments of each request_store call
        self.outcomes = []              # filled by a test, emptied by take_outcomes()
        self._ids = itertools.count(1)  # request numbers, as the real engine hands them out
        self.unanswered = []            # (number, key) of requests no outcome has answered yet
        self.copy_folder = None         # what the real engine's copy_folder gives; a test may set it

    def storable(self):
        return set(self.can_store)

    def cable_only(self):
        return set(self.cable)

    def keyboard_keys(self):
        return set(self.keyboards)

    def store_kinds(self):
        return set(self.can_store), set(self.cable), set(self.keyboards)

    def request_store(self, key, *, rainbow=False, **kwargs):
        self.store_requests.append((key, rainbow))
        self.store_kwargs.append(kwargs)
        number = next(self._ids)
        self.unanswered.append((number, key))
        return number

    def answer(self, key):
        """The number of the oldest unanswered request on `key`, or a number never handed out."""
        for entry in self.unanswered:
            if entry[1] == key:
                self.unanswered.remove(entry)
                return entry[0]
        return next(self._ids)

    def take_outcomes(self):
        out, self.outcomes = self.outcomes, []
        return out

    def start(self, cfg):
        raise AssertionError("the engine thread must not start in a test")

    def stop(self, timeout=3):
        pass

    def apply(self, cfg):
        self.applied.append(copy.deepcopy(cfg))

    def device_list(self):
        return list(self.devices)


class Dialogs:
    """Stands in for messagebox, simpledialog and colorchooser: answers come from a script, calls are recorded."""

    def __init__(self):
        self.calls = []        # (kind, title, message)
        self.answers = {}      # kind -> list of answers, consumed in order
        self.unexpected = []

    def _ask(self, kind, title, message):
        self.calls.append((kind, title, message))
        script = self.answers.get(kind)
        if not script:
            self.unexpected.append((kind, title, message))
            raise AssertionError(f"unexpected dialog {kind}: {title!r} {message!r}")
        return script.pop(0)

    # messagebox
    def showerror(self, title=None, message=None, **kw):
        return self._ask("showerror", title, message)

    def showinfo(self, title=None, message=None, **kw):
        return self._ask("showinfo", title, message)

    def askyesno(self, title=None, message=None, **kw):
        return self._ask("askyesno", title, message)

    def askokcancel(self, title=None, message=None, **kw):
        return self._ask("askokcancel", title, message)

    # simpledialog
    def askstring(self, title=None, prompt=None, **kw):
        return self._ask("askstring", title, prompt)

    # colorchooser
    def askcolor(self, color=None, **kw):
        return self._ask("askcolor", kw.get("title"), color)


def _clear(root):
    for job in root.tk.call("after", "info"):
        root.after_cancel(job)
    for w in list(root.winfo_children()):
        w.destroy()


@pytest.fixture(scope="module")
def shared_root():
    """One hidden Tk root for the whole module: creating a fresh Tk() per test fails now and then
    on this Windows Python ("Can't find a usable init.tcl")."""
    root = tk.Tk()
    root.withdraw()
    yield root
    _clear(root)
    root.destroy()


@pytest.fixture
def make_app(monkeypatch, tmp_path, shared_root):
    """make_app(cfg, devices) -> App with a hidden window; nothing real is touched."""
    apps = []
    callback_errors = []

    def reuse_root():
        _clear(shared_root)
        return shared_root

    def build(cfg=BASE, devices=DEVS, storable=(), cable=(), keyboards=()):
        saved = []
        dialogs = Dialogs()
        devices = list(devices)

        def save_config(c):
            saved.append(copy.deepcopy(c))

        def no_autostart_change(enabled):
            raise AssertionError("the Run entry must not be changed in a test")

        monkeypatch.setattr(ui.eng, "CONFIG", tmp_path / "config.json")
        monkeypatch.setattr(ui.eng, "load_config", lambda: copy.deepcopy(cfg))
        monkeypatch.setattr(ui.eng, "save_config", save_config)
        monkeypatch.setattr(ui.eng, "Engine",
                            lambda on_status=None: FakeEngine(devices, on_status, storable, cable, keyboards))
        monkeypatch.setattr(ui.winutil, "apps_use_light_theme", lambda: False)
        monkeypatch.setattr(ui.winutil, "autostart_enabled", lambda: False)
        monkeypatch.setattr(ui.winutil, "set_autostart", no_autostart_change)
        monkeypatch.setattr(ui, "messagebox", dialogs)
        monkeypatch.setattr(ui, "simpledialog", dialogs)
        monkeypatch.setattr(ui, "colorchooser", dialogs)
        monkeypatch.setattr(ui.tk, "Tk", reuse_root)

        app = ui.App()
        apps.append(app)
        app.root.report_callback_exception = lambda exc, val, tb: callback_errors.append(val)
        app.saved, app.dialogs = saved, dialogs
        app._style()
        app._build_window()
        assert app.icon is None
        return app

    yield build

    _clear(shared_root)
    for app in apps:
        assert not app.dialogs.unexpected, f"unexpected dialogs: {app.dialogs.unexpected}"
    assert not callback_errors, f"errors in Tk callbacks: {callback_errors}"


def flush(app):
    app.root.update()


def cfg_with(**changes):
    cfg = copy.deepcopy(BASE)
    cfg.update(copy.deepcopy(changes))
    return cfg


def menu_items(app):
    return {item.text: item for item in app._menu()}


def save_enabled(app):
    return not app._save_btn.instate(["disabled"])


# ---------------------------------------------------------------- window and the dot

def test_window_builds_and_shows_the_active_preset_without_a_dot(make_app):
    app = make_app()
    flush(app)
    assert app._preset_var.get() == "Night red"
    assert not app.preset_dirty()
    assert save_enabled(app)  # old form: saving adds brightness and device settings


def test_brightness_change_on_a_loaded_old_preset_shows_the_dot(make_app):
    app = make_app()
    app.load_preset("Night red")
    app._on_brightness("lt100", "30")
    assert app.cfg["active_preset"] == "Night red"
    assert app.cfg["devices"]["lt100"]["brightness"] == 30
    assert app.preset_dirty()
    assert app._preset_var.get() == "Night red •"
    assert save_enabled(app)


def test_colour_change_in_the_window_keeps_the_active_preset(make_app):
    app = make_app()
    applied_before = len(app.engine.applied)
    app._hex_entered("004DFF", None)
    assert app.cfg["active_preset"] == "Night red"
    assert app.cfg["color"] == "004DFF"
    assert app.preset_dirty()
    assert app._preset_var.get() == "Night red •"
    assert len(app.engine.applied) == applied_before + 1


def test_colour_picker_and_device_colour_keep_the_active_preset(make_app):
    app = make_app()
    app.dialogs.answers["askcolor"] = [((0, 77, 255), "#004dff"), ((0, 255, 0), "#00ff00")]
    app._pick_all()
    assert app.cfg["active_preset"] == "Night red" and app.cfg["color"] == "004DFF"
    app._pick_device("lt100")
    assert app.cfg["active_preset"] == "Night red"
    assert app.cfg["sync"] is False and app.cfg["devices"]["lt100"]["color"] == "00FF00"
    app._sync_var.set(True)
    app._on_sync()
    assert app.cfg["active_preset"] == "Night red"


def test_a_single_edit_applies_once_and_saves_later(make_app):
    app = make_app()
    applied_before = len(app.engine.applied)
    app._on_brightness(None, "40")
    assert len(app.engine.applied) == applied_before + 1
    assert app.saved == []
    assert app._save_job is not None


# ---------------------------------------------------------------- Save

def test_save_writes_the_full_setup_and_clears_the_dot(make_app):
    app = make_app()
    app.load_preset("Night red")
    app._on_brightness("lt100", "30")
    app.save_active_preset()
    assert app.cfg["presets"]["Night red"] == presets.snapshot(app.cfg)
    assert app.cfg["presets"]["Night red"]["devices"]["lt100"]["brightness"] == 30
    assert not app.preset_dirty()
    assert app._preset_var.get() == "Night red"
    assert len(app.saved) == 1  # written now, not after the 400 ms timer
    assert app.saved[0]["presets"]["Night red"] == presets.snapshot(app.cfg)
    assert app._save_job is None
    assert not save_enabled(app)  # new form and no dot


def test_the_first_save_makes_no_copy_of_the_settings(make_app, tmp_path):
    (tmp_path / "config.json").write_text("{}\n", encoding="utf-8")   # a settings file already there
    app = make_app()
    app.save_active_preset()
    assert len(app.saved) == 1
    assert sorted(p.name for p in tmp_path.iterdir() if p.name.startswith("config.pre")) == []
    assert not hasattr(ui.eng, "backup_config_once")


def test_a_second_save_writes_again(make_app):
    app = make_app()
    app.save_active_preset()
    app._on_brightness(None, "50")
    assert app.preset_dirty()
    app.save_active_preset()
    assert len(app.saved) == 2
    assert app.cfg["presets"]["Night red"]["brightness"] == 50


def test_save_is_disabled_without_an_active_preset(make_app):
    app = make_app(cfg_with(active_preset=None))
    assert app._save_btn.instate(["disabled"])
    assert app._preset_var.get() == ""
    before = copy.deepcopy(app.cfg)
    app.save_active_preset()
    assert app.cfg == before
    assert app.saved == []


def test_active_preset_naming_a_missing_preset_counts_as_none(make_app):
    app = make_app(cfg_with(active_preset="Gone"))
    flush(app)
    assert app._preset_var.get() == ""
    assert app._save_btn.instate(["disabled"])
    assert not app.preset_dirty()
    app.save_active_preset()
    assert "Gone" not in app.cfg["presets"]
    assert app.saved == []


# ---------------------------------------------------------------- loading and switching

def test_loading_a_full_preset_moves_the_device_sliders(make_app):
    app = make_app(cfg_with(presets={"Night red": "FF2000", "Desk": DESK}))
    app.load_preset("Desk")
    flush(app)
    row = app._rows["lt100"]
    assert row["bvar"].get() == 30
    assert row["blabel"].cget("text") == "30%"
    assert row["hex"].get() == "#004DFF"
    assert row["swatch"].cget("bg").upper() == "#004DFF"
    assert app.cfg["active_preset"] == "Desk"
    assert not app.preset_dirty()
    assert app._preset_var.get() == "Desk"
    sent = app.engine.applied[-1]
    assert sent["sync"] is False
    assert sent["devices"]["lt100"] == {"color": "004DFF", "brightness": 30}


def test_picking_the_active_preset_again_undoes_edits(make_app):
    app = make_app(cfg_with(presets={"Night red": "FF2000", "Desk": DESK}))
    app.load_preset("Desk")
    app._on_brightness("lt100", "80")
    app._hex_entered("#00FF00", "k100air")
    assert app.preset_dirty()
    app.load_preset("Desk")
    assert app.cfg["devices"]["lt100"]["brightness"] == 30
    assert app.cfg["devices"]["k100air"]["color"] == "FF2000"
    assert app._rows["lt100"]["bvar"].get() == 30
    assert not app.preset_dirty()
    assert app._preset_var.get() == "Desk"


def test_switching_presets_drops_unsaved_changes_without_a_dialog(make_app):
    app = make_app()
    app.load_preset("Night red")
    app._on_brightness(None, "40")
    assert app.preset_dirty()
    app.load_preset("Work blue")
    assert app.cfg["active_preset"] == "Work blue"
    assert app.cfg["color"] == "004DFF"
    assert app.cfg["presets"]["Night red"] == "FF2000"
    assert not app.preset_dirty()
    assert app._preset_var.get() == "Work blue"
    assert app.dialogs.calls == []


def test_selecting_in_the_box_loads_that_preset_while_the_dot_shows(make_app):
    app = make_app()
    app.load_preset("Night red")
    app._on_brightness(None, "40")
    assert app._preset_var.get() == "Night red •"
    app._preset_box.current(list(app.cfg["presets"]).index("Work blue"))
    app._preset_box.event_generate("<<ComboboxSelected>>")
    flush(app)
    assert app.cfg["active_preset"] == "Work blue"
    assert app.cfg["color"] == "004DFF"
    assert not app.preset_dirty()
    assert app._preset_var.get() == "Work blue"


def test_selecting_a_name_that_ends_in_a_dot(make_app):
    app = make_app(cfg_with(presets={"Night red": "FF2000", "Night red •": "00FF00"}))
    app._preset_box.current(1)
    app._preset_box.event_generate("<<ComboboxSelected>>")
    assert app.cfg["active_preset"] == "Night red •"
    assert app.cfg["color"] == "00FF00"


# ---------------------------------------------------------------- Delete and Save as…

def test_delete_works_while_the_dot_is_showing(make_app):
    app = make_app()
    app.load_preset("Night red")
    app._on_brightness(None, "40")
    assert app._preset_var.get() == "Night red •"
    app.dialogs.answers["askyesno"] = [True]
    app._delete_preset()
    assert "Night red" not in app.cfg["presets"]
    assert app.cfg["active_preset"] is None
    assert app._preset_var.get() == ""
    assert not app.preset_dirty()
    assert [c[0] for c in app.dialogs.calls] == ["askyesno"]


def test_delete_asks_first(make_app):
    app = make_app()
    app.dialogs.answers["askyesno"] = [False]
    app._delete_preset()
    assert "Night red" in app.cfg["presets"]
    assert app.cfg["active_preset"] == "Night red"


def test_save_as_trims_and_stores_the_full_setup(make_app):
    app = make_app()
    app._on_brightness("lt100", "30")
    app.dialogs.answers["askstring"] = ["  Desk  "]
    app._save_preset()
    assert app.cfg["presets"]["Desk"] == presets.snapshot(app.cfg)
    assert "  Desk  " not in app.cfg["presets"]
    assert app.cfg["active_preset"] == "Desk"
    assert app._preset_var.get() == "Desk"
    assert not app.preset_dirty()
    assert len(app.saved) == 1 and app.saved[0]["presets"]["Desk"] == presets.snapshot(app.cfg)
    assert [c[0] for c in app.dialogs.calls] == ["askstring"]  # no notice about the shared colour


def test_save_as_refuses_empty_and_too_long_names(make_app):
    app = make_app()
    before = copy.deepcopy(app.cfg["presets"])
    app.dialogs.answers["askstring"] = ["   ", "x" * 41, None]
    app.dialogs.answers["showerror"] = [None]
    app._save_preset()
    app._save_preset()
    app._save_preset()
    assert app.cfg["presets"] == before
    assert app.cfg["active_preset"] == "Night red"
    assert app.saved == []
    assert [c[0] for c in app.dialogs.calls] == ["askstring", "askstring", "showerror", "askstring"]


def test_save_as_accepts_a_forty_character_name(make_app):
    app = make_app()
    app.dialogs.answers["askstring"] = ["x" * 40]
    app._save_preset()
    assert presets.is_full(app.cfg["presets"]["x" * 40])


def test_save_as_existing_name_in_other_case_asks_first(make_app):
    app = make_app()
    app._on_brightness(None, "60")
    app.dialogs.answers["askstring"] = ["night RED", "night RED"]
    app.dialogs.answers["askyesno"] = [False, True]
    app._save_preset()
    assert app.cfg["presets"]["Night red"] == "FF2000"
    assert "night RED" not in app.cfg["presets"]
    assert app.saved == []
    app._save_preset()
    assert app.cfg["presets"]["Night red"] == presets.snapshot(app.cfg)
    assert "night RED" not in app.cfg["presets"]
    assert app.cfg["active_preset"] == "Night red"
    assert [c[0] for c in app.dialogs.calls] == ["askstring", "askyesno", "askstring", "askyesno"]


# ---------------------------------------------------------------- tray

def test_tray_quick_colour_clears_the_active_preset(make_app):
    app = make_app()
    app.load_preset("Night red")
    app._on_brightness(None, "40")
    app.set_all_colour("00E5FF")
    assert app.cfg["active_preset"] is None
    assert app.cfg["color"] == "00E5FF"
    assert not app.preset_dirty()
    assert app._preset_var.get() == ""
    assert app._save_btn.instate(["disabled"])


def test_unusable_presets_do_not_break_the_window_or_the_menu(make_app):
    bad = {"Bad1": 5, "Bad2": None, "Bad3": {"color": "nope"}, "Bad4": [],
           "Odd": {"color": "8A2BE2", "brightness": "x", "devices": 5}, "Night red": "FF2000"}
    app = make_app(cfg_with(presets=bad))
    flush(app)
    items = menu_items(app)
    for name in ("Bad1", "Bad2", "Bad3", "Bad4"):
        assert items[f"{name}  (unusable)"].enabled is False
    assert items["Odd  (#8A2BE2)"].enabled is True
    assert items["Night red  (#FF2000)"].enabled is True

    before = copy.deepcopy(app.cfg)
    app.load_preset("Bad1")
    assert app.cfg == before
    assert app._status_lbl.cget("text") == "Preset 'Bad1' is unusable (check config.json)"

    app.load_preset("Odd")
    assert app.cfg["active_preset"] == "Odd"
    assert app.cfg["color"] == "8A2BE2"
    assert app.cfg["brightness"] == 100
    applied = len(app.engine.applied)
    app._on_brightness("lt100", "50")
    assert app.cfg["devices"]["lt100"]["brightness"] == 50
    assert len(app.engine.applied) == applied + 1


def test_active_preset_naming_an_unusable_preset_counts_as_none(make_app):
    app = make_app(cfg_with(presets={"Bad1": 5}, active_preset="Bad1"))
    assert app._preset_var.get() == ""
    assert app._save_btn.instate(["disabled"])
    app.dialogs.answers["askyesno"] = []
    app._delete_preset()
    assert "Bad1" in app.cfg["presets"]


def test_menu_labels(make_app):
    app = make_app(cfg_with(presets={"Night red": "FF2000", "Desk": DESK,
                                     "Shared": dict(DESK, sync=True, color="004DFF")}))
    items = menu_items(app)
    assert "Night red  (#FF2000)" in items
    assert "Desk  (per-device)" in items
    assert "Shared  (#004DFF)" in items
    assert items["Night red  (#FF2000)"].checked is True
    assert items["Desk  (per-device)"].checked is False


def test_menu_tick_stays_with_unsaved_changes(make_app):
    app = make_app()
    app.load_preset("Night red")
    app._on_brightness(None, "40")
    assert app.preset_dirty()
    assert menu_items(app)["Night red  (#FF2000)"].checked is True


def all_menu_items(menu):
    """Every item of a pystray menu, submenus included."""
    for item in menu.items:
        yield item
        if item.submenu:
            yield from all_menu_items(item.submenu)


def no_tk_from_the_tray(monkeypatch):
    """Make every read of a Tk variable fail, as it can when the tray thread asks a Tk that has gone."""
    def no_tk(self):
        raise RuntimeError("Tk read from the tray thread")
    for cls in (tk.Variable, tk.BooleanVar, tk.IntVar, tk.StringVar, tk.DoubleVar):
        monkeypatch.setattr(cls, "get", no_tk)


@pytest.mark.parametrize("on", [False, True])
def test_the_tray_menu_reads_no_tk_state(make_app, monkeypatch, on):
    app = make_app()
    app._autostart_var.set(on)
    menu = app._menu()
    no_tk_from_the_tray(monkeypatch)
    states = {}
    for item in all_menu_items(menu):
        states[item.text] = (item.checked, item.enabled, item.radio)
    assert states["Start with Windows"][0] is on
    assert states["Off"][0] is False and states["Onboard effects"][0] is False
    assert states["Night red  (#FF2000)"][0] is True


def test_the_tray_autostart_state_follows_the_checkbox_and_toggles(make_app, monkeypatch):
    app = make_app()  # the fixture reports Start with Windows as off at launch
    enabled = [False]
    monkeypatch.setattr(ui.winutil, "autostart_enabled", lambda: enabled[0])

    def autostart_shown():
        return menu_items(app)["Start with Windows"].checked

    def set_autostart(value):
        enabled[0] = value
    monkeypatch.setattr(ui.winutil, "set_autostart", set_autostart)
    assert app._autostart_on is False and autostart_shown() is False

    app._autostart_var.set(True)  # what a click on the window's checkbox does first
    assert app._autostart_on is True
    app.toggle_autostart(True)    # then its command
    assert enabled[0] is True and app._autostart_on is True and autostart_shown() is True

    app.toggle_autostart()        # the tray menu's item
    assert enabled[0] is False and app._autostart_on is False and autostart_shown() is False

    def refuse(value):
        raise RuntimeError("access denied")
    monkeypatch.setattr(ui.winutil, "set_autostart", refuse)
    app.dialogs.answers["showerror"] = [None]
    app._autostart_var.set(True)
    app.toggle_autostart(True)    # fails: the checkbox and the tray go back to off
    assert app._autostart_var.get() is False
    assert app._autostart_on is False and autostart_shown() is False


# ---------------------------------------------------------------- devices

def test_a_device_attached_after_saving_does_not_show_the_dot(make_app):
    app = make_app()
    app.save_active_preset()
    assert not app.preset_dirty()
    app.engine.devices.append(("mm800", "MM800 RGB POLARIS", "Mousepad · USB"))
    app._refresh(rebuild_rows=True)
    assert "mm800" in app._rows
    assert not app.preset_dirty()
    assert app._preset_var.get() == "Night red"


def test_a_device_attached_after_loading_an_old_preset_does_not_show_the_dot(make_app):
    app = make_app()
    app.load_preset("Night red")
    app.engine.devices.append(("mm800", "MM800 RGB POLARIS", "Mousepad · USB"))
    app._refresh(rebuild_rows=True)
    assert "mm800" in app.cfg["devices"]
    assert not app.preset_dirty()
    assert app._preset_var.get() == "Night red"
    app._on_brightness("mm800", "40")
    assert app.cfg["devices"]["mm800"]["brightness"] == 40
    assert not app.preset_dirty()  # the baseline does not know this device: nothing to compare
    app._on_brightness("lt100", "40")
    assert app.preset_dirty()
    assert app._preset_var.get() == "Night red •"


def failing_save(cfg):
    raise OSError("disk full")


def test_a_failing_save_does_not_crash(make_app, monkeypatch, caplog):
    app = make_app()
    clock = [1000.0]
    app._now = lambda: clock[0]
    app._status = STATUS
    monkeypatch.setattr(ui.eng, "save_config", failing_save)
    with caplog.at_level(logging.WARNING, logger="leanrgbcontrol.ui"):
        app.save_active_preset()
    warnings = [r for r in caplog.records if r.levelno == logging.WARNING]
    assert len(warnings) == 1
    assert presets.is_full(app.cfg["presets"]["Night red"])
    assert app._status_lbl.cget("text") == "Could not save config.json"
    clock[0] += 4.9
    app._poll_status()
    assert app._status_lbl.cget("text") == "Could not save config.json"
    clock[0] += 0.2
    app._poll_status()
    assert app._status_lbl.cget("text") == NORMAL


def test_a_failing_save_as_shows_the_notice(make_app, monkeypatch, caplog):
    app = make_app()
    monkeypatch.setattr(ui.eng, "save_config", failing_save)
    app.dialogs.answers["askstring"] = ["Desk"]
    with caplog.at_level(logging.WARNING, logger="leanrgbcontrol.ui"):
        app._save_preset()
    assert presets.is_full(app.cfg["presets"]["Desk"])
    assert app.cfg["active_preset"] == "Desk"
    assert app._status_lbl.cget("text") == "Could not save config.json"


def test_a_failing_delayed_save_stays_silent(make_app, monkeypatch, caplog):
    app = make_app()
    app._status_lbl.configure(text="before")
    monkeypatch.setattr(ui.eng, "save_config", failing_save)
    app._on_brightness(None, "40")
    with caplog.at_level(logging.WARNING, logger="leanrgbcontrol.ui"):
        app._flush_save()  # what the 400 ms timer runs
    assert len([r for r in caplog.records if r.levelno == logging.WARNING]) == 1
    assert app._status_lbl.cget("text") == "before"
    assert app._notice is None


def test_wireless_row_uses_the_cable_settings(make_app):
    app = make_app(devices=[("k100air-wl", "K100 RGB AIR", "Keyboard · Wireless")])
    app._on_brightness("k100air-wl", "40")
    assert app.cfg["devices"]["k100air"]["brightness"] == 40
    assert "k100air-wl" not in app.cfg["devices"]
    assert app._rows["k100air-wl"]["bvar"].get() == 40


def test_every_refresh_sets_the_row_sliders_from_the_config(make_app):
    app = make_app()
    app.cfg["devices"]["lt100"]["brightness"] = 25
    app._refresh()
    assert app._rows["lt100"]["bvar"].get() == 25
    assert app._rows["lt100"]["blabel"].cget("text") == "25%"


# ---------------------------------------------------------------- brightness

def disabled(widget):
    return widget.instate(["disabled"])


def test_quick_buttons_exist_with_the_right_labels(make_app):
    app = make_app()
    groups = [app._all_quick] + [row["quick"] for row in app._rows.values()]
    assert len(groups) == 3
    for buttons in groups:
        assert [b["text"] for b in buttons] == ["0", "50", "100"]
        for b in buttons:
            assert app.root.getboolean(b.cget("takefocus")) is False
            assert b.cget("style") == "Quick.TButton"


def test_overall_quick_button_sets_slider_label_and_config(make_app):
    app = make_app()
    applied = len(app.engine.applied)
    app._all_quick[1].invoke()
    assert app.cfg["brightness"] == 50
    assert app._bright_var.get() == 50
    assert app._bright_lbl.cget("text") == "50%"
    assert len(app.engine.applied) == applied + 1
    assert app.engine.applied[-1]["brightness"] == 50


def test_device_quick_button_sets_that_device_only(make_app):
    app = make_app()
    app._rows["lt100"]["quick"][0].invoke()
    assert app.cfg["devices"]["lt100"]["brightness"] == 0
    assert app.cfg["devices"]["k100air"]["brightness"] == 100
    assert app.cfg["brightness"] == 100
    assert app._rows["lt100"]["bvar"].get() == 0
    assert app._rows["lt100"]["blabel"].cget("text") == "0%"
    assert app._rows["k100air"]["bvar"].get() == 100
    assert app.engine.applied[-1]["devices"]["lt100"]["brightness"] == 0


def test_quick_button_twice_applies_once(make_app):
    app = make_app()
    applied = len(app.engine.applied)
    app._all_quick[2].invoke()
    app._all_quick[2].invoke()
    assert len(app.engine.applied) == applied
    app._all_quick[0].invoke()
    app._all_quick[2].invoke()
    assert len(app.engine.applied) == applied + 2
    assert app.cfg["brightness"] == 100
    assert app._bright_var.get() == 100
    assert app._bright_lbl.cget("text") == "100%"


def test_set_brightness_works_during_a_refresh(make_app):
    app = make_app()
    applied = len(app.engine.applied)
    app._building = True
    app.set_brightness("lt100", 50)
    assert app.cfg["devices"]["lt100"]["brightness"] == 50
    assert app._rows["lt100"]["bvar"].get() == 50
    assert app._rows["lt100"]["blabel"].cget("text") == "50%"
    assert len(app.engine.applied) == applied + 1


def test_quick_button_marks_the_preset_dirty(make_app):
    app = make_app()
    app.load_preset("Night red")
    assert not app.preset_dirty()
    app._rows["k100air"]["quick"][1].invoke()
    assert app.cfg["active_preset"] == "Night red"
    assert app.preset_dirty()
    assert app._preset_var.get() == "Night red •"
    assert save_enabled(app)


def test_locked_colours_leave_brightness_controls_enabled(make_app):
    app = make_app()
    assert app.cfg["sync"] is True and app.cfg["mode"] == "colour"
    for row in app._rows.values():
        for w in ("name", "sub", "scale", "blabel"):
            assert not disabled(row[w]), w
        assert not any(disabled(b) for b in row["quick"])
        assert disabled(row["entry"])
    assert not any(disabled(b) for b in app._all_quick)
    assert not disabled(app._bright_lbl)


def test_unlocked_colours_enable_the_hex_field(make_app):
    app = make_app(cfg_with(sync=False))
    for row in app._rows.values():
        for w in ("entry", "name", "sub", "scale", "blabel"):
            assert not disabled(row[w]), w
        assert not any(disabled(b) for b in row["quick"])
    app._sync_var.set(True)
    app._on_sync()
    assert all(disabled(row["entry"]) for row in app._rows.values())
    assert not any(disabled(row["scale"]) for row in app._rows.values())


@pytest.mark.parametrize("mode", ["off", "onboard"])
def test_off_mode_disables_sliders_and_quick_buttons(make_app, mode):
    app = make_app(cfg_with(mode=mode))
    for row in app._rows.values():
        assert disabled(row["scale"])
        assert disabled(row["blabel"])
        assert all(disabled(b) for b in row["quick"])
    assert all(disabled(b) for b in app._all_quick)
    assert disabled(app._bright_lbl)
    before = copy.deepcopy(app.cfg)
    applied = len(app.engine.applied)
    app._all_quick[0].invoke()
    app._rows["lt100"]["quick"][0].invoke()
    assert app.cfg == before
    assert len(app.engine.applied) == applied


def test_unlocking_copies_the_shared_colour_to_every_known_device(make_app):
    devices = {"k100air": {"color": "00FF00", "brightness": 100}, "lt100": {"color": "0000FF", "brightness": 100},
               "mm800": {"color": "123456", "brightness": 70}}
    app = make_app(cfg_with(devices=devices))
    assert "mm800" not in app._rows
    app._sync_var.set(False)
    app._on_sync()
    assert app.cfg["sync"] is False
    assert {k: d["color"] for k, d in app.cfg["devices"].items()} == {"k100air": "FF2000", "lt100": "FF2000", "mm800": "FF2000"}
    assert app.cfg["devices"]["mm800"]["brightness"] == 70

    # the other way out of locked colours: giving one device its own colour
    app._sync_var.set(True)
    app._on_sync()
    app.cfg["devices"]["mm800"]["color"] = "123456"
    app._hex_entered("#00FF00", "k100air")
    assert app.cfg["sync"] is False
    assert app.cfg["devices"]["k100air"]["color"] == "00FF00"
    assert app.cfg["devices"]["lt100"]["color"] == "FF2000"
    assert app.cfg["devices"]["mm800"]["color"] == "FF2000"


def test_slider_drag_still_works(make_app):
    app = make_app()
    label = app._rows["k100air"]["blabel"]
    applied = len(app.engine.applied)
    app._on_brightness("k100air", "37.6")
    assert app.cfg["devices"]["k100air"]["brightness"] == 37
    assert label.cget("text") == "37%"
    assert app._rows["k100air"]["bvar"].get() == 37
    assert len(app.engine.applied) == applied + 1
    app._on_brightness(None, "12.2")
    assert app.cfg["brightness"] == 12
    assert app._bright_lbl.cget("text") == "12%"


# ---------------------------------------------------------------- unusable presets and stored values out of range

BAD_PRESETS = {"Night red": "FF2000", "Bad1": 5, "Work blue": "004DFF"}


def test_picking_an_unusable_preset_in_the_box_shows_the_active_one_again(make_app):
    app = make_app(cfg_with(presets=BAD_PRESETS))
    app.load_preset("Night red")
    app._on_brightness(None, "40")
    assert app._preset_var.get() == "Night red •"
    before = copy.deepcopy(app.cfg)
    app._preset_box.current(list(app.cfg["presets"]).index("Bad1"))
    app._preset_box.event_generate("<<ComboboxSelected>>")
    flush(app)
    assert app._preset_var.get() == "Night red •"
    assert app.cfg == before
    assert app._active_preset() == "Night red"
    app.save_active_preset()
    assert presets.is_full(app.cfg["presets"]["Night red"])
    assert app.cfg["presets"]["Bad1"] == 5
    app.dialogs.answers["askyesno"] = [False]
    app._delete_preset()
    assert app.dialogs.calls[-1] == ("askyesno", "LeanRGBControl", "Delete preset 'Night red'?")


def test_loading_an_unknown_name_refreshes_the_box(make_app):
    app = make_app()
    app._preset_var.set("Something")
    app.load_preset("Something")
    assert app._preset_var.get() == "Night red"


STATUS = {"devices": [("k100air", "K100 RGB AIR"), ("lt100", "iCUE LT100 Smart Lighting Tower")], "state": "colour", "keepalive": "idle"}
NORMAL = "2 devices · colour · keep-alive idle"


def test_unusable_preset_notice_outlives_a_status_poll_for_five_seconds(make_app):
    app = make_app(cfg_with(presets=BAD_PRESETS))
    clock = [1000.0]
    app._now = lambda: clock[0]
    app._status = STATUS
    app.load_preset("Bad1")
    notice = "Preset 'Bad1' is unusable (check config.json)"
    assert app._status_lbl.cget("text") == notice
    clock[0] += 4.9
    app._poll_status()  # its rescheduled poll is a second away; the fixture cancels it
    assert app._status_lbl.cget("text") == notice
    clock[0] += 0.2
    app._poll_status()
    assert app._status_lbl.cget("text") == NORMAL
    clock[0] += 1
    app._poll_status()
    assert app._status_lbl.cget("text") == NORMAL


def test_delete_works_for_a_preset_named_with_the_empty_string(make_app):
    app = make_app(cfg_with(presets={"": "FF2000", "Work blue": "004DFF"}, active_preset=""))
    app.dialogs.answers["askyesno"] = [True]
    app._delete_preset()
    assert "" not in app.cfg["presets"]
    assert app.cfg["active_preset"] is None
    assert [c[0] for c in app.dialogs.calls] == ["askyesno"]


@pytest.mark.parametrize("stored, shown", [(30.0, 30), ("x", 100), (250, 100), (-5, 0), (True, 100), (None, 100), (49.6, 50)])
def test_rows_show_a_normalised_device_brightness(make_app, stored, shown):
    app = make_app(cfg_with(devices={"k100air": {"color": "FF2000", "brightness": 100},
                                     "lt100": {"color": "FF2000", "brightness": stored}}))
    flush(app)
    row = app._rows["lt100"]
    assert row["bvar"].get() == shown
    assert row["blabel"].cget("text") == f"{shown}%"
    app._refresh()
    assert row["bvar"].get() == shown
    assert row["blabel"].cget("text") == f"{shown}%"


@pytest.mark.parametrize("stored, shown", [(49.6, 50), ("x", 100), (250, 100), (False, 100)])
def test_all_devices_shows_a_normalised_overall_brightness(make_app, stored, shown):
    app = make_app(cfg_with(brightness=stored))
    flush(app)
    assert app._bright_var.get() == shown
    assert app._bright_lbl.cget("text") == f"{shown}%"


def test_unusable_active_preset_is_not_ticked_in_the_menu(make_app):
    app = make_app(cfg_with(presets=BAD_PRESETS, active_preset="Bad1"))
    item = menu_items(app)["Bad1  (unusable)"]
    assert item.enabled is False
    assert item.checked is False
    assert menu_items(app)["Night red  (#FF2000)"].checked is False


# ---------------------------------------------------------------- brightness set during a refresh, and the wireless row

def test_a_nested_refresh_keeps_the_building_flag(make_app):
    app = make_app()
    app._building = True
    app._refresh()
    assert app._building is True
    app._building = False
    app._refresh()
    assert app._building is False


def test_set_brightness_from_inside_a_real_refresh(make_app):
    app = make_app()
    device_list = app.engine.device_list
    calls = []

    def device_list_that_sets_brightness():
        if not calls:
            calls.append(1)
            app.set_brightness("lt100", 40)
        return device_list()

    app.engine.device_list = device_list_that_sets_brightness
    applied = len(app.engine.applied)
    app._refresh(rebuild_rows=True)
    assert calls == [1]
    assert app._building is False
    assert app.cfg["devices"]["lt100"]["brightness"] == 40
    assert app._rows["lt100"]["bvar"].get() == 40
    assert app._rows["lt100"]["blabel"].cget("text") == "40%"
    assert len(app.engine.applied) == applied + 1


def test_wireless_row_quick_button_uses_the_cable_settings(make_app):
    app = make_app(devices=[("k100air-wl", "K100 RGB AIR", "Keyboard · Wireless")])
    app._rows["k100air-wl"]["quick"][0].invoke()
    assert app.cfg["devices"]["k100air"]["brightness"] == 0
    assert "k100air-wl" not in app.cfg["devices"]
    assert app._rows["k100air-wl"]["bvar"].get() == 0
    assert app._rows["k100air-wl"]["blabel"].cget("text") == "0%"


def test_set_brightness_to_the_default_creates_no_entry(make_app):
    app = make_app()
    del app.cfg["devices"]["lt100"]
    before = copy.deepcopy(app.cfg["devices"])
    applied = len(app.engine.applied)
    app.set_brightness("lt100", 100)
    assert app.cfg["devices"] == before
    assert len(app.engine.applied) == applied
    assert app._save_job is None
    app.set_brightness("lt100", 40)
    assert app.cfg["devices"]["lt100"] == {"color": "FF2000", "brightness": 40}
    assert len(app.engine.applied) == applied + 1


# ---------------------------------------------------------------- launch, leftover entries, the preset box, tray menu text

def test_dot_from_launch_for_a_device_quick_button(make_app):
    app = make_app()  # old-form active preset, never picked in the box
    flush(app)
    assert not app.preset_dirty()
    assert app._preset_var.get() == "Night red"
    app._rows["lt100"]["quick"][1].invoke()
    assert app.preset_dirty()
    assert app._preset_var.get() == "Night red •"
    assert save_enabled(app)


def test_dot_from_launch_for_the_overall_brightness(make_app):
    app = make_app()
    assert not app.preset_dirty()
    app._all_quick[1].invoke()
    assert app.preset_dirty()
    assert app._preset_var.get() == "Night red •"
    assert save_enabled(app)


def test_save_from_launch_stores_the_new_form_and_clears_the_dot(make_app):
    app = make_app()
    app._rows["lt100"]["quick"][1].invoke()
    assert app.preset_dirty()
    app.save_active_preset()
    assert presets.is_full(app.cfg["presets"]["Night red"])
    assert app.cfg["presets"]["Night red"]["devices"]["lt100"]["brightness"] == 50
    assert not app.preset_dirty()
    assert app._preset_var.get() == "Night red"
    assert not save_enabled(app)


def test_launch_with_an_attached_device_that_has_no_entry_shows_no_dot(make_app):
    app = make_app(cfg_with(devices={"k100air": {"color": "FF2000", "brightness": 100}}))
    flush(app)
    assert "lt100" in app.cfg["devices"]  # added by building the rows
    assert not app.preset_dirty()
    assert app._preset_var.get() == "Night red"
    app._rows["k100air"]["quick"][1].invoke()
    assert app.preset_dirty()


def test_window_builds_with_a_huge_brightness(make_app):
    app = make_app(cfg_with(brightness=10**400, devices={"k100air": {"color": "FF2000", "brightness": 100},
                                                         "lt100": {"color": "FF2000", "brightness": 10**400}}))
    flush(app)
    assert app._bright_var.get() == 100
    assert app._bright_lbl.cget("text") == "100%"
    assert app._rows["lt100"]["bvar"].get() == 100
    assert app._rows["lt100"]["blabel"].cget("text") == "100%"


WL_ENTRY = {"color": "00FF00", "brightness": 40}
WL_DEVICES = {"k100air": {"color": "FF2000", "brightness": 100}, "lt100": {"color": "FF2000", "brightness": 100},
              "k100air-wl": WL_ENTRY}


def test_leftover_wireless_entries_stay_out_of_presets_and_are_left_alone(make_app):
    app = make_app(cfg_with(devices=WL_DEVICES))
    assert not app.preset_dirty()
    app._rows["lt100"]["quick"][1].invoke()
    app.save_active_preset()
    assert "k100air-wl" not in app.cfg["presets"]["Night red"]["devices"]
    assert set(app.cfg["presets"]["Night red"]["devices"]) == {"k100air", "lt100"}
    assert app.cfg["devices"]["k100air-wl"] == WL_ENTRY
    assert not app.preset_dirty()

    app.load_preset("Night red")
    assert app.cfg["devices"]["k100air-wl"] == WL_ENTRY
    assert not app.preset_dirty()

    app._sync_var.set(False)
    app._on_sync()
    assert app.cfg["sync"] is False
    assert app.cfg["devices"]["k100air"]["color"] == "FF2000"
    assert app.cfg["devices"]["k100air-wl"] == WL_ENTRY


def test_leftover_wireless_entry_does_not_show_the_dot_for_an_old_preset(make_app):
    app = make_app(cfg_with(devices=WL_DEVICES))
    app.cfg["devices"]["k100air-wl"]["brightness"] = 10  # not read by anything
    app._refresh()
    assert not app.preset_dirty()
    assert app._preset_var.get() == "Night red"
    app.load_preset("Work blue")
    app.cfg["devices"]["k100air-wl"]["brightness"] = 20
    assert not app.preset_dirty()


def test_mouse_wheel_over_the_preset_box_does_nothing(make_app):
    app = make_app(cfg_with(active_preset="Work blue"))
    app._on_brightness(None, "40")
    assert app._preset_var.get() == "Work blue •"
    before = copy.deepcopy(app.cfg)
    app._preset_box.event_generate("<MouseWheel>", delta=-120)
    app._preset_box.event_generate("<MouseWheel>", delta=120)
    flush(app)
    assert app.cfg["active_preset"] == "Work blue"
    assert app.cfg == before
    assert app._preset_var.get() == "Work blue •"


def test_ampersand_in_a_preset_name_is_doubled_in_the_tray(make_app):
    app = make_app(cfg_with(presets={"Night red": "FF2000", "Black & white": "FFFFFF"}))
    items = menu_items(app)
    assert "Black && white  (#FFFFFF)" in items
    items["Black && white  (#FFFFFF)"](None)
    flush(app)
    assert app.cfg["active_preset"] == "Black & white"
    assert app.cfg["color"] == "FFFFFF"
    assert menu_items(app)["Black && white  (#FFFFFF)"].checked is True


def test_ampersand_in_a_quick_colour_name_is_doubled_in_the_tray(make_app, monkeypatch):
    monkeypatch.setattr(ui.eng, "QUICK_COLOURS", {"Black & white": "FFFFFF"})
    app = make_app()
    quick = {item.text: item for item in menu_items(app)["Quick colours"].submenu.items}
    assert list(quick) == ["Black && white  (#FFFFFF)"]
    quick["Black && white  (#FFFFFF)"](None)
    flush(app)
    assert app.cfg["color"] == "FFFFFF"
    assert app.cfg["active_preset"] is None


# ---------------------------------------------------------------- storing on a device

STORE_DEVS = [("k100air", "K100 RGB AIR", "Keyboard · USB"), ("mm800", "MM800 RGB POLARIS", "Mousepad · USB"),
              ("lnp", "Lighting Node PRO", "Controller · 2 channels"),
              ("lt100", "iCUE LT100 Smart Lighting Tower", "Controller · 1 channel")]
HUBS = {"lnp", "lt100"}
SUBTITLES = {key: sub for key, _, sub in STORE_DEVS}
LABELS = {key: label for key, label, _ in STORE_DEVS}


def store_app(make_app, explained=True, devices=STORE_DEVS, storable=HUBS, **changes):
    """A window with two hubs that can store; the clock is app.clock[0], read through _now."""
    cfg = cfg_with(**changes)
    if explained:
        cfg["store_explained"] = True
    app = make_app(cfg, devices, storable=storable)
    clock = [1000.0]
    app._now = lambda: clock[0]
    app.clock = clock
    return app


def outcome(key, ok=True, stored=None, error=None, attempted=True, id=None, restore_failed=False):
    return {"id": id, "key": key, "label": LABELS.get(key, key), "ok": ok, "attempted": attempted, "stored": stored,
            "error": error, "restore_failed": restore_failed}


def finish(app, *outcomes):
    """The engine reports outcomes; the next poll picks them up.

    An outcome without a number answers the oldest unanswered request on its key, or else carries a
    number the window never sent.
    """
    for o in outcomes:
        if o["id"] is None:
            o["id"] = app.engine.answer(o["key"])
        else:
            app.engine.unanswered = [e for e in app.engine.unanswered if e[0] != o["id"]]
    app.engine.outcomes.extend(outcomes)
    app._poll_status()


def show_notices(app):
    """Every notice the window shows from now on, in order."""
    shown = []
    show = app._show_notice
    app._show_notice = lambda text: shown.append(text) or show(text)
    return shown


def polls_scheduled(app):
    """How many status polls are waiting in Tk's timer list."""
    scripts = [app.root.tk.splitlist(app.root.tk.call("after", "info", job))[0]
               for job in app.root.tk.splitlist(app.root.tk.call("after", "info"))]
    return sum("_poll_status" in str(script) for script in scripts)


def type_line(app, key):
    return app._rows[key]["sub"].cget("text")


def store_btn(app, key):
    return app._rows[key]["store"]


def test_store_button_only_on_rows_that_can_store(make_app):
    app = store_app(make_app)
    for key in ("lnp", "lt100"):
        b = store_btn(app, key)
        assert b["text"] == "Store"
        assert app.root.getboolean(b.cget("takefocus")) is False
        assert b.cget("style") == "Quick.TButton"
        assert not disabled(b)
        assert b.bind("<Button-3>")
    for key in ("k100air", "mm800"):
        assert "store" not in app._rows[key]
    column = app._rows["lnp"]["quick"][-1].grid_info()["column"] + 1
    assert sorted(w["text"] for w in app._dev_frame.grid_slaves(column=column)) == ["Store", "Store"]


def test_first_click_explains_once_and_sends_one_request(make_app):
    app = store_app(make_app, explained=False)
    app._on_brightness(None, "40")  # a delayed save is waiting
    assert app._save_job is not None
    applied = len(app.engine.applied)
    app.dialogs.answers["askokcancel"] = [True]
    app._store_clicked("lnp")
    assert [c[0] for c in app.dialogs.calls] == ["askokcancel"]
    assert app.dialogs.calls[0][2] == ui.STORE_EXPLANATION
    assert app.engine.store_requests == [("lnp", False)]
    assert app.cfg["store_explained"] is True
    assert len(app.saved) == 1 and app.saved[0]["store_explained"] is True
    assert app._save_job is None
    assert len(app.engine.applied) == applied


def test_the_explanation_covers_the_points(make_app):
    text = ui.STORE_EXPLANATION
    for words in ("memory", "replaces", "cannot be read back", "storing something else", "limited",
                  "settled", "right-click", "rainbow"):
        assert words in text, words


def test_cancelling_the_explanation_sends_nothing(make_app):
    app = store_app(make_app, explained=False)
    app.dialogs.answers["askokcancel"] = [False, False, False]
    app._store_clicked("lnp")
    menu = app._store_menu("lt100")
    menu.invoke(0)
    menu.invoke(1)
    assert [c[0] for c in app.dialogs.calls] == ["askokcancel"] * 3
    assert app.engine.store_requests == []
    assert not app.cfg.get("store_explained")
    assert app.saved == []
    assert app._storing == {}
    assert not disabled(store_btn(app, "lnp"))


def test_later_clicks_do_not_explain_again(make_app):
    app = store_app(make_app, explained=False)
    app.dialogs.answers["askokcancel"] = [True]
    app._store_clicked("lnp")
    finish(app, outcome("lnp", stored="FF2000"))
    app._store_clicked("lnp")
    app._store_menu("lt100").invoke(1)
    assert [c[0] for c in app.dialogs.calls] == ["askokcancel"]
    assert app.engine.store_requests == [("lnp", False), ("lnp", False), ("lt100", True)]


def test_an_explained_config_never_explains(make_app):
    app = store_app(make_app)
    app._store_clicked("lnp")
    assert app.dialogs.calls == []
    assert app.engine.store_requests == [("lnp", False)]
    assert app.saved == []


def test_click_disables_the_button_until_the_outcome(make_app):
    app = store_app(make_app)
    app._store_clicked("lnp")
    assert disabled(store_btn(app, "lnp"))
    assert not disabled(store_btn(app, "lt100"))
    assert list(app._storing) == ["lnp"] and list(app._storing["lnp"]) == [1]
    app._store_clicked("lnp")
    app._store_menu("lnp").invoke(1)
    assert app.engine.store_requests == [("lnp", False)]
    finish(app, outcome("lnp", stored="FF2000"))
    assert not disabled(store_btn(app, "lnp"))
    assert app._storing == {}


def test_pending_state_survives_a_row_rebuild(make_app):
    app = store_app(make_app)
    app._store_clicked("lnp")
    old = store_btn(app, "lnp")
    del app.engine.devices[0]
    app._refresh(rebuild_rows=True)
    assert "k100air" not in app._rows
    assert store_btn(app, "lnp") is not old
    assert disabled(store_btn(app, "lnp"))
    assert not disabled(store_btn(app, "lt100"))


def test_a_store_without_result_says_so_at_ten_seconds_and_gives_up_at_sixty(make_app):
    app = store_app(make_app, stored={"lnp": "00FF00"})
    notices = show_notices(app)
    app._store_clicked("lnp")
    app.clock[0] = 1009.9
    app._poll_status()
    assert disabled(store_btn(app, "lnp"))
    assert notices == []

    app.clock[0] = 1010.0
    app._poll_status()
    assert disabled(store_btn(app, "lnp"))
    assert notices == ["Still storing on Lighting Node PRO…"]
    assert app._status_lbl.cget("text") == "Still storing on Lighting Node PRO…"
    for second in range(11, 60):
        app.clock[0] = 1000.0 + second
        app._poll_status()
        assert disabled(store_btn(app, "lnp")), second
    assert app.clock[0] == 1059.0
    assert notices == ["Still storing on Lighting Node PRO…"]
    assert app.saved == []
    assert type_line(app, "lnp").endswith(" · stored: #00FF00")

    app.clock[0] = 1060.0
    app._poll_status()
    assert not disabled(store_btn(app, "lnp"))
    assert app._storing == {}
    assert notices[1:] == ["No result from Lighting Node PRO; what it holds is unknown"]
    assert type_line(app, "lnp") == "Controller · 2 channels · stored: unknown"
    assert app.cfg["stored"] == {"lnp": "unknown"}
    assert len(app.saved) == 1 and app.saved[0]["stored"] == {"lnp": "unknown"}

    app.clock[0] = 1200.0
    app._poll_status()
    assert len(notices) == 2 and len(app.saved) == 1


def test_a_late_outcome_for_a_given_up_request_does_not_end_a_newer_wait(make_app):
    app = store_app(make_app)
    app._store_clicked("lnp")
    app.clock[0] = 1060.0
    app._poll_status()
    assert not disabled(store_btn(app, "lnp"))
    app._store_clicked("lnp")
    assert app.engine.store_requests == [("lnp", False), ("lnp", False)]
    assert disabled(store_btn(app, "lnp"))

    finish(app, outcome("lnp", stored="FF2000", id=1))
    assert disabled(store_btn(app, "lnp"))
    assert list(app._storing["lnp"]) == [2]
    assert app.cfg["stored"] == {"lnp": "FF2000"}
    assert app._status_lbl.cget("text") == "Stored #FF2000 on Lighting Node PRO"

    app.clock[0] = 1070.0  # ten seconds after the second request
    notices = show_notices(app)
    app._poll_status()
    assert notices == ["Still storing on Lighting Node PRO…"]

    finish(app, outcome("lnp", stored="00FF00", id=2))
    assert not disabled(store_btn(app, "lnp"))
    assert app._storing == {}
    assert app.cfg["stored"] == {"lnp": "00FF00"}


def test_waits_on_two_rows_are_independent(make_app):
    app = store_app(make_app)
    notices = show_notices(app)
    app._store_clicked("lnp")
    app.clock[0] = 1005.0
    app._store_menu("lt100").invoke(1)
    assert disabled(store_btn(app, "lnp")) and disabled(store_btn(app, "lt100"))

    app.clock[0] = 1010.0
    app._poll_status()
    assert notices == ["Still storing on Lighting Node PRO…"]
    finish(app, outcome("lt100", stored="rainbow"))
    assert not disabled(store_btn(app, "lt100"))
    assert disabled(store_btn(app, "lnp"))

    app.clock[0] = 1015.0
    app._poll_status()
    app.clock[0] = 1060.0
    app._poll_status()
    assert notices == ["Still storing on Lighting Node PRO…", "Stored the rainbow effect on iCUE LT100 Smart Lighting Tower",
                       "No result from Lighting Node PRO; what it holds is unknown"]
    assert not disabled(store_btn(app, "lnp"))
    assert app.cfg["stored"] == {"lnp": "unknown", "lt100": "rainbow"}


def test_two_waits_reaching_ten_seconds_together_give_one_notice(make_app):
    app = store_app(make_app)
    notices = show_notices(app)
    app._store_clicked("lnp")
    app._store_clicked("lt100")
    app.clock[0] = 1010.0
    app._poll_status()
    assert notices == ["Still storing on Lighting Node PRO… · Still storing on iCUE LT100 Smart Lighting Tower…"]


def test_a_failed_restore_is_added_to_the_notice(make_app):
    app = store_app(make_app)
    finish(app, outcome("lnp", stored="FF2000", restore_failed=True),
           outcome("lt100", ok=False, error="no reply", restore_failed=True))
    assert app._status_lbl.cget("text") == (
        "Stored #FF2000 on Lighting Node PRO (could not return to the app's colour) · "
        "Could not store on iCUE LT100 Smart Lighting Tower: no reply (could not return to the app's colour)")
    assert app.cfg["stored"] == {"lnp": "FF2000", "lt100": "unknown"}


def test_the_status_poll_survives_an_error(make_app, caplog):
    app = store_app(make_app)
    real_take = app.engine.take_outcomes
    calls = []

    def fail_once():
        calls.append(1)
        if len(calls) == 1:
            raise RuntimeError("broken outcome")
        return real_take()
    app.engine.take_outcomes = fail_once
    assert polls_scheduled(app) == 0

    with caplog.at_level(logging.ERROR, logger="leanrgbcontrol.ui"):
        app._poll_status()
    assert polls_scheduled(app) == 1
    assert "broken outcome" in caplog.text

    app._store_clicked("lnp")
    finish(app, outcome("lnp", stored="FF2000"))
    assert not disabled(store_btn(app, "lnp"))
    assert polls_scheduled(app) == 2


def test_a_failed_save_after_a_store_is_not_hidden(make_app, monkeypatch, caplog):
    app = store_app(make_app)
    monkeypatch.setattr(ui.eng, "save_config", failing_save)
    with caplog.at_level(logging.WARNING, logger="leanrgbcontrol.ui"):
        finish(app, outcome("lnp", stored="FF2000"))
        assert app._status_lbl.cget("text") == "Stored #FF2000 on Lighting Node PRO · Could not save config.json"

        app._store_clicked("lt100")
        app.clock[0] = 1060.0
        app._poll_status()
    assert app._status_lbl.cget("text") == (
        "No result from iCUE LT100 Smart Lighting Tower; what it holds is unknown · Could not save config.json")
    assert app.cfg["stored"] == {"lnp": "FF2000", "lt100": "unknown"}


def test_black_asks_first(make_app):
    app = store_app(make_app, mode="off")
    app.dialogs.answers["askyesno"] = [False, True]
    app._store_clicked("lnp")
    assert app.engine.store_requests == []
    assert app._storing == {}
    question = app.dialogs.calls[0][2]
    assert "dark" in question and "not running" in question
    app._store_clicked("lnp")
    assert app.engine.store_requests == [("lnp", False)]
    # the rainbow is not black: no question
    app._store_menu("lt100").invoke(1)
    assert app.engine.store_requests == [("lnp", False), ("lt100", True)]
    assert [c[0] for c in app.dialogs.calls] == ["askyesno", "askyesno"]

    app = store_app(make_app, brightness=0)
    app.dialogs.answers["askyesno"] = [False, True]
    app._store_clicked("lt100")
    assert app.engine.store_requests == []
    app._store_menu("lt100").invoke(0)
    assert app.engine.store_requests == [("lt100", False)]

    app = store_app(make_app)  # a colour that is not black asks nothing
    app._store_clicked("lt100")
    assert app.engine.store_requests == [("lt100", False)]
    assert app.dialogs.calls == []


def test_menu_entries_and_requests(make_app):
    app = store_app(make_app)
    menu = app._store_menu("lnp")
    assert isinstance(menu, tk.Menu)
    assert menu.index("end") == 2
    assert [menu.entrycget(i, "label") for i in range(3)] == [
        "Store current colour on device", "Restore rainbow effect", "About storing…"]
    menu.invoke(0)
    assert app.engine.store_requests == [("lnp", False)]
    finish(app, outcome("lnp", stored="FF2000"))
    menu.invoke(1)
    assert app.engine.store_requests == [("lnp", False), ("lnp", True)]
    finish(app, outcome("lnp", stored="rainbow"))
    app.dialogs.answers["showinfo"] = [None]
    menu.invoke(2)
    assert app.engine.store_requests == [("lnp", False), ("lnp", True)]
    assert app.dialogs.calls == [("showinfo", "LeanRGBControl", ui.STORE_EXPLANATION)]


def test_right_click_on_a_disabled_button_does_nothing(make_app):
    app = store_app(make_app)
    popups = []
    app._popup_menu = popups.append
    app._store_clicked("lnp")
    app._store_right_click("lnp")
    assert popups == []
    finish(app, outcome("lnp", stored="FF2000"))
    app._store_right_click("lnp")
    assert len(popups) == 1
    assert [popups[0].entrycget(i, "label") for i in range(3)][0] == "Store current colour on device"
    store_btn(app, "lt100").event_generate("<Button-3>")
    assert len(popups) == 2
    app._store_right_click("k100air")  # a row that cannot store
    assert len(popups) == 2
    assert app.engine.store_requests == [("lnp", False)]


def test_store_is_disabled_in_onboard_mode_and_enabled_in_off(make_app):
    app = store_app(make_app, mode="onboard")
    popups = []
    app._popup_menu = popups.append
    assert all(disabled(store_btn(app, k)) for k in HUBS)
    app._store_clicked("lnp")
    app._store_right_click("lnp")
    assert app.engine.store_requests == [] and popups == []
    app.set_mode("off")
    assert not any(disabled(store_btn(app, k)) for k in HUBS)
    assert disabled(app._rows["lnp"]["scale"]) and all(disabled(b) for b in app._rows["lnp"]["quick"])
    app.set_mode("colour")
    assert not any(disabled(store_btn(app, k)) for k in HUBS)
    app.set_mode("onboard")
    assert all(disabled(store_btn(app, k)) for k in HUBS)


def test_successful_outcome_sets_the_note_and_saves_at_once(make_app):
    app = store_app(make_app)
    applied = len(app.engine.applied)
    assert type_line(app, "lnp") == "Controller · 2 channels"
    finish(app, outcome("lnp", stored="3F0800"))
    assert type_line(app, "lnp") == "Controller · 2 channels · stored: #3F0800"
    assert type_line(app, "lt100") == "Controller · 1 channel"
    assert app.cfg["stored"] == {"lnp": "3F0800"}
    assert len(app.saved) == 1 and app.saved[0]["stored"] == {"lnp": "3F0800"}
    assert app._save_job is None
    assert len(app.engine.applied) == applied
    assert app._status_lbl.cget("text") == "Stored #3F0800 on Lighting Node PRO"


def test_rainbow_outcome_note(make_app):
    app = store_app(make_app)
    finish(app, outcome("lt100", stored="rainbow"))
    assert type_line(app, "lt100") == "Controller · 1 channel · stored: rainbow"
    assert app.cfg["stored"] == {"lt100": "rainbow"}
    assert app._status_lbl.cget("text") == "Stored the rainbow effect on iCUE LT100 Smart Lighting Tower"


def test_failed_attempt_sets_the_note_to_unknown(make_app):
    app = store_app(make_app, stored={"lnp": "00FF00"})
    assert type_line(app, "lnp").endswith(" · stored: #00FF00")
    finish(app, outcome("lnp", ok=False, error="no reply"))
    assert type_line(app, "lnp") == "Controller · 2 channels · stored: unknown"
    assert app.cfg["stored"] == {"lnp": "unknown"}
    assert len(app.saved) == 1
    assert app._status_lbl.cget("text") == "Could not store on Lighting Node PRO: no reply"


def test_failure_without_attempt_leaves_the_note(make_app):
    app = store_app(make_app, stored={"lnp": "00FF00"})
    app._store_clicked("lnp")
    finish(app, outcome("lnp", ok=False, attempted=False, error="device not attached"))
    assert type_line(app, "lnp") == "Controller · 2 channels · stored: #00FF00"
    assert app.cfg["stored"] == {"lnp": "00FF00"}
    assert app._status_lbl.cget("text") == "Could not store on Lighting Node PRO: device not attached"
    assert not disabled(store_btn(app, "lnp"))


def test_two_outcomes_give_one_notice(make_app):
    app = store_app(make_app)
    app._store_clicked("lnp")
    app._store_menu("lt100").invoke(1)
    finish(app, outcome("lnp", stored="00FF00"), outcome("lt100", stored="rainbow"))
    notice = "Stored #00FF00 on Lighting Node PRO · Stored the rainbow effect on iCUE LT100 Smart Lighting Tower"
    assert app._status_lbl.cget("text") == notice
    assert app._notice[0] == notice
    assert app.cfg["stored"] == {"lnp": "00FF00", "lt100": "rainbow"}
    assert len(app.saved) == 1
    assert app._storing == {}
    app.clock[0] += 4.9
    app._poll_status()
    assert app._status_lbl.cget("text") == notice


def test_outcome_for_a_row_that_is_gone_does_not_raise(make_app):
    app = store_app(make_app)
    app._store_clicked("lnp")
    app.engine.devices[:] = [d for d in app.engine.devices if d[0] != "lnp"]
    app._refresh(rebuild_rows=True)
    assert "lnp" not in app._rows
    finish(app, outcome("lnp", stored="FF2000"))
    assert app._storing == {}
    assert app.cfg["stored"] == {"lnp": "FF2000"}
    assert app._status_lbl.cget("text") == "Stored #FF2000 on Lighting Node PRO"


def test_wireless_style_key_uses_the_settings_key_for_the_note(make_app):
    app = store_app(make_app, devices=[("x-wl", "X", "Thing · Wireless")], storable={"x-wl"})
    finish(app, outcome("x-wl", stored="112233"))
    assert app.cfg["stored"] == {"x": "112233"}
    assert type_line(app, "x-wl") == "Thing · Wireless · stored: #112233"


@pytest.mark.parametrize("stored", [[], 5, {"lnp": 7}, {"lnp": "nope"}, {"lnp": "GGGGGG"}, {"lnp": "FF20001"},
                                    {"lnp": None}, "FF2000"])
def test_malformed_stored_values_show_no_note(make_app, stored):
    app = store_app(make_app, stored=stored)
    flush(app)
    for key in app._rows:
        assert type_line(app, key) == SUBTITLES[key]
    app._refresh()
    app._refresh(rebuild_rows=True)
    assert type_line(app, "lnp") == SUBTITLES["lnp"]


def test_an_outcome_replaces_a_stored_value_that_is_not_an_object(make_app):
    app = store_app(make_app, stored=[])
    finish(app, outcome("lnp", stored="FF2000"))
    assert app.cfg["stored"] == {"lnp": "FF2000"}
    assert type_line(app, "lnp").endswith(" · stored: #FF2000")


def test_note_is_refreshed_not_only_built(make_app):
    app = store_app(make_app)
    label = app._rows["lnp"]["sub"]
    app.cfg["stored"] = {"lnp": "rainbow", "lt100": "00ff00"}
    app._refresh()
    assert app._rows["lnp"]["sub"] is label
    assert type_line(app, "lnp") == "Controller · 2 channels · stored: rainbow"
    assert type_line(app, "lt100") == "Controller · 1 channel · stored: #00FF00"
    assert type_line(app, "k100air") == "Keyboard · USB"


@pytest.mark.parametrize("dark", ["device brightness 0", "device colour black"])
def test_black_asks_first_for_a_dark_device_setting(make_app, dark):
    app = store_app(make_app)
    if dark == "device brightness 0":
        app.set_brightness("lnp", 0)
    else:
        app._set_device_colour("lnp", "000000")
        assert app.cfg["sync"] is False  # "Same colour for all devices" is off
    assert app.cfg["brightness"] == 100 and app.cfg["mode"] == "colour"
    app.dialogs.answers["askyesno"] = [False]
    app._store_clicked("lnp")
    assert [c[0] for c in app.dialogs.calls] == ["askyesno"]
    assert "black" in app.dialogs.calls[0][2]
    assert app.engine.store_requests == []
    assert app._storing == {}


RealEngine = ui.eng.Engine  # taken at import, before make_app puts the fake engine in its place


class HubStub:
    """A light the real engine can store on; `fail` names a call that raises."""
    can_store = True

    def __init__(self, key, label, fail=None):
        self.key, self.label, self.subtitle = key, label, "Controller"
        self.fail = fail
        self.calls = []

    def _call(self, name, *args):
        self.calls.append((name, *args))
        if name == self.fail:
            raise OSError("unplugged")

    def store(self, rgb):
        self._call("store", rgb)

    def store_rainbow(self):
        self._call("store_rainbow")

    def set_color(self, rgb):
        self._call("set_color", rgb)

    def release(self):
        self._call("release")


def test_the_window_reads_outcomes_made_by_the_real_engine(make_app):
    app = store_app(make_app)
    real = RealEngine()  # its thread is never started
    lnp = HubStub("lnp", "Lighting Node PRO")
    lt100 = HubStub("lt100", "iCUE LT100 Smart Lighting Tower", fail="set_color")
    real._devs = [(light.key, light.label, light.subtitle, light) for light in (lnp, lt100)]
    real._cfg = copy.deepcopy(app.cfg)

    first = app._store_menu("lnp")
    first.invoke(1)
    app._store_clicked("lt100")
    numbers = [n for n, _ in app.engine.unanswered]
    real._handle_request(ui.eng.StoreRequest("lnp", rainbow=True, id=numbers[0]))
    real._handle_request(ui.eng.StoreRequest("lt100", id=numbers[1]))
    app.engine.take_outcomes = real.take_outcomes
    app._poll_status()

    assert lnp.calls == [("store_rainbow",), ("set_color", (255, 32, 0))]
    assert app._storing == {}
    assert not disabled(store_btn(app, "lnp")) and not disabled(store_btn(app, "lt100"))
    assert app.cfg["stored"] == {"lnp": "rainbow", "lt100": "FF2000"}
    assert app._status_lbl.cget("text") == (
        "Stored the rainbow effect on Lighting Node PRO · "
        "Stored #FF2000 on iCUE LT100 Smart Lighting Tower (could not return to the app's colour)")


def quit_app(app, monkeypatch, *, during_stop=()):
    """Quit the window; `during_stop` are outcomes the engine reports while stop() waits for it.
    Destroying the shared root is replaced by a no-op; dialogs would fail the test."""
    events = []
    monkeypatch.setattr(app.root, "destroy", lambda: None)
    real_save = ui.eng.save_config
    monkeypatch.setattr(ui.eng, "save_config", lambda c: (events.append("save"), real_save(c)))

    def stop(timeout=3):
        events.append("stop")
        for o in during_stop:
            if o["id"] is None:
                o["id"] = app.engine.answer(o["key"])
            app.engine.outcomes.append(o)
    app.engine.stop = stop
    notices = show_notices(app)
    app.quit()
    assert notices == []
    return events


def test_quit_with_nothing_pending_saves_once_before_stopping(make_app, monkeypatch):
    app = store_app(make_app, stored={"lnp": "00FF00"})
    events = quit_app(app, monkeypatch)
    assert events == ["save", "stop"]
    assert len(app.saved) == 1 and app.saved[0]["stored"] == {"lnp": "00FF00"}


def test_an_outcome_arriving_during_quit_is_saved(make_app, monkeypatch):
    app = store_app(make_app, stored={"lnp": "00FF00"})
    app._store_clicked("lnp")
    app._store_menu("lt100").invoke(1)
    events = quit_app(app, monkeypatch, during_stop=[outcome("lnp", stored="FF2000"),
                                                     outcome("lt100", ok=False, error="no reply")])
    assert events == ["save", "stop", "save"]
    assert app.saved[-1]["stored"] == {"lnp": "FF2000", "lt100": "unknown"}
    assert app._storing == {}


def test_a_wait_without_outcome_at_quit_saves_unknown(make_app, monkeypatch):
    app = store_app(make_app, stored={"lnp": "00FF00", "lt100": "rainbow"})
    app._store_clicked("lnp")
    events = quit_app(app, monkeypatch)
    assert events == ["save", "stop", "save"]
    assert app.saved[-1]["stored"] == {"lnp": "unknown", "lt100": "rainbow"}


def test_a_request_not_carried_out_at_quit_keeps_the_previous_value(make_app, monkeypatch):
    app = store_app(make_app, stored={"lnp": "00FF00"})
    app._store_clicked("lnp")
    events = quit_app(app, monkeypatch, during_stop=[
        outcome("lnp", ok=False, attempted=False, error="the app is closing")])
    assert events == ["save", "stop"]
    assert app.cfg["stored"] == {"lnp": "00FF00"}
    assert len(app.saved) == 1


# ---------------------------------------------------------------- storing on the K100 RGB AIR

KB_DEVS = [("k100air", "K100 RGB AIR", "Keyboard · USB"), ("lnp", "Lighting Node PRO", "Controller · 2 channels")]
WL_DEVS = [("k100air-wl", "K100 RGB AIR", "Keyboard · Wireless"), ("lnp", "Lighting Node PRO", "Controller · 2 channels")]
FOLDER = r"C:\Users\someone\AppData\Local\LeanRGBControl"
H1 = "1a2b3c4d" + "e" * 56
H2 = "99887766" + "f" * 56
WAIT = " · wait 30 seconds before unplugging it or switching it off"
KEPT = " · keep connected for 30 s"


def kb_app(make_app, explained=True, hub_explained=True, wireless=False, **changes):
    """A window with the K100 RGB AIR (by cable, or on the receiver) and one hub; clock as store_app."""
    cfg = cfg_with(**changes)
    if explained:
        cfg["keyboard_store_explained"] = True
    if hub_explained:
        cfg["store_explained"] = True
    if wireless:
        app = make_app(cfg, WL_DEVS, storable={"lnp"}, cable={"k100air-wl"})
    else:
        app = make_app(cfg, KB_DEVS, storable={"k100air", "lnp"}, keyboards={"k100air"})
    app.engine.copy_folder = FOLDER
    clock = [1000.0]
    app._now = lambda: clock[0]
    app.clock = clock
    return app


def kb_outcome(verdict, action="store", found=None, written=False, error=None, other_sha256=None, id=None,
               key="k100air", label="K100 RGB AIR", restore_failed=False, copy_path=None):
    """An outcome as the engine makes it for the keyboard."""
    ok = verdict in ("stored", "already holds", "read")
    return {"id": id, "key": key, "label": label, "ok": ok, "attempted": written,
            "stored": found if ok else None, "error": None if ok else (error or verdict),
            "restore_failed": restore_failed, "action": action, "verdict": verdict, "written": written,
            "found": found, "other_sha256": other_sha256, "copy_path": copy_path, "wait_s": 30 if written else 0}


def test_keyboard_constants():
    assert ui.KEYBOARD_STORE_GIVE_UP_SECONDS == 90
    assert not hasattr(ui, "KEEP_CONNECTED_SECONDS")    # the keep-connected time is the outcome's wait_s
    assert ui.CABLE_NOTICE == "Connect the K100 RGB AIR by its USB cable to store on it. Nothing was written."
    assert ui.KEYBOARD_STORE_EXPLANATION == (
        "Store writes the colour into the keyboard's own memory, so it shows it whenever this app is not running.\n\n"
        "• Close other RGB software first.\n"
        "• It works only while the keyboard is connected by its USB cable.\n"
        "• It replaces the lighting effect stored on the keyboard.\n"
        "• Keep the keyboard connected and switched on for 30 seconds after a store.\n"
        "• The memory can be written a limited number of times. Store when the colour is settled.\n"
        "• To undo, right-click Store and choose \"Restore factory effect\".")


@pytest.mark.parametrize("wireless", [False, True])
def test_both_keyboard_rows_get_a_store_button(make_app, wireless):
    app = kb_app(make_app, wireless=wireless)
    key = "k100air-wl" if wireless else "k100air"
    for k in (key, "lnp"):
        b = store_btn(app, k)
        assert b["text"] == "Store" and b.cget("style") == "Quick.TButton"
        assert not disabled(b)
        assert b.bind("<Button-3>")
    app.set_mode("onboard")
    assert disabled(store_btn(app, key))


def test_the_wireless_row_only_tells_the_user_to_connect_the_cable(make_app):
    app = kb_app(make_app, explained=False, hub_explained=False, wireless=True)
    notices = show_notices(app)
    popups = []
    app._popup_menu = popups.append
    app._store_clicked("k100air-wl")
    app._store_right_click("k100air-wl")
    store_btn(app, "k100air-wl").event_generate("<Button-3>")
    store_btn(app, "k100air-wl").invoke()
    assert notices == [ui.CABLE_NOTICE] * 4
    assert app._status_lbl.cget("text") == ui.CABLE_NOTICE
    assert app.engine.store_requests == [] and app.engine.store_kwargs == []
    assert popups == [] and app.dialogs.calls == []
    assert app._storing == {} and app.saved == []
    assert not disabled(store_btn(app, "k100air-wl"))


def test_the_keyboard_explanation_is_asked_once_with_its_own_flag(make_app):
    app = kb_app(make_app, explained=False)  # the hubs' explanation was accepted, the keyboard's not
    app.dialogs.answers["askokcancel"] = [True]
    app._store_clicked("k100air")
    assert app.dialogs.calls == [("askokcancel", "LeanRGBControl", ui.KEYBOARD_STORE_EXPLANATION)]
    assert app.engine.store_requests == [("k100air", False)] and app.engine.store_kwargs == [{}]
    assert app.cfg["keyboard_store_explained"] is True
    assert len(app.saved) == 1 and app.saved[0]["keyboard_store_explained"] is True
    finish(app, kb_outcome("stored", found="FF2000", written=True))
    app.clock[0] += 30
    app._poll_status()
    app._store_menu("k100air").invoke(1)
    assert len(app.dialogs.calls) == 1
    assert app.engine.store_requests == [("k100air", False), ("k100air", True)]


def test_the_keyboard_flag_is_not_the_hubs_flag(make_app):
    app = kb_app(make_app, explained=True, hub_explained=False)
    app._store_clicked("k100air")
    assert app.dialogs.calls == []
    assert app.engine.store_requests == [("k100air", False)]
    app.dialogs.answers["askokcancel"] = [True]
    app._store_clicked("lnp")
    assert app.dialogs.calls == [("askokcancel", "LeanRGBControl", ui.STORE_EXPLANATION)]
    assert app.cfg["store_explained"] is True

    app = kb_app(make_app, explained=False, hub_explained=True)
    app.dialogs.answers["askokcancel"] = [True]
    app._store_menu("k100air").invoke(1)  # Restore asks too
    assert app.dialogs.calls == [("askokcancel", "LeanRGBControl", ui.KEYBOARD_STORE_EXPLANATION)]
    assert app.engine.store_requests == [("k100air", True)]
    assert app.cfg["store_explained"] is True and app.cfg["keyboard_store_explained"] is True


def test_cancelling_the_keyboard_explanation_sends_nothing(make_app):
    app = kb_app(make_app, explained=False)
    app.dialogs.answers["askokcancel"] = [False, False, False]
    app._store_clicked("k100air")
    menu = app._store_menu("k100air")
    menu.invoke(0)
    menu.invoke(1)
    assert [c[2] for c in app.dialogs.calls] == [ui.KEYBOARD_STORE_EXPLANATION] * 3
    assert app.engine.store_requests == []
    assert "keyboard_store_explained" not in app.cfg
    assert app.saved == [] and app._storing == {}
    assert not disabled(store_btn(app, "k100air"))


def test_read_never_explains_and_sends_read_only(make_app):
    app = kb_app(make_app, explained=False, mode="off")  # black: Read asks nothing either
    app._store_menu("k100air").invoke(2)
    assert app.dialogs.calls == []
    assert app.engine.store_requests == [("k100air", False)]
    assert app.engine.store_kwargs == [{"read_only": True}]
    assert "keyboard_store_explained" not in app.cfg
    assert disabled(store_btn(app, "k100air"))


def test_the_keyboard_menu(make_app):
    app = kb_app(make_app)
    menu = app._store_menu("k100air")
    assert menu.index("end") == 3
    assert [menu.entrycget(i, "label") for i in range(4)] == [
        "Store current colour on keyboard", "Restore factory effect", "Read what is stored",
        "About storing on the keyboard…"]
    menu.invoke(0)
    finish(app, kb_outcome("already holds", found="FF2000"))
    menu.invoke(1)
    finish(app, kb_outcome("already holds", action="factory", found="factory"))
    menu.invoke(2)
    finish(app, kb_outcome("read", action="read", found="factory"))
    app.dialogs.answers["showinfo"] = [None]
    menu.invoke(3)
    assert app.engine.store_requests == [("k100air", False), ("k100air", True), ("k100air", False)]
    assert app.engine.store_kwargs == [{}, {}, {"read_only": True}]
    assert app.dialogs.calls == [("showinfo", "LeanRGBControl", ui.KEYBOARD_STORE_EXPLANATION)]
    # the hub's menu is as it was
    hub = app._store_menu("lnp")
    assert [hub.entrycget(i, "label") for i in range(hub.index("end") + 1)] == [
        "Store current colour on device", "Restore rainbow effect", "About storing…"]


def test_right_click_on_the_keyboard_row_opens_its_menu(make_app):
    app = kb_app(make_app)
    popups = []
    app._popup_menu = popups.append
    store_btn(app, "k100air").event_generate("<Button-3>")
    assert len(popups) == 1 and popups[0].entrycget(2, "label") == "Read what is stored"
    assert app.engine.store_requests == []


def test_black_asks_for_a_keyboard_store_only(make_app):
    app = kb_app(make_app, mode="off")
    app.dialogs.answers["askyesno"] = [False]
    app._store_clicked("k100air")
    assert app.engine.store_requests == []
    assert "black" in app.dialogs.calls[0][2]
    app._store_menu("k100air").invoke(1)
    assert app.engine.store_requests == [("k100air", True)]
    assert len(app.dialogs.calls) == 1


def test_a_factory_store_shows_the_keep_connected_note_and_greys_store_for_30_s(make_app):
    app = kb_app(make_app, stored={"k100air": "00FF00"})
    popups = []
    app._popup_menu = popups.append
    app._store_menu("k100air").invoke(1)
    app.clock[0] = 1001.0
    finish(app, kb_outcome("stored", action="factory", found="factory", written=True))
    assert app.cfg["stored"] == {"k100air": "factory"}
    assert len(app.saved) == 1 and app.saved[0]["stored"] == {"k100air": "factory"}
    assert app._status_lbl.cget("text") == "Stored the factory effect on K100 RGB AIR" + WAIT
    assert type_line(app, "k100air") == "Keyboard · USB · stored: factory effect" + KEPT
    assert app._keep_connected == {"k100air": (1031.0, 30)}
    assert disabled(store_btn(app, "k100air")) and not disabled(store_btn(app, "lnp"))
    app._store_clicked("k100air")
    app._store_right_click("k100air")
    app._store_menu("k100air").invoke(2)
    assert app.engine.store_requests == [("k100air", True)] and popups == []

    app.clock[0] = 1030.9
    app._poll_status()
    assert disabled(store_btn(app, "k100air"))
    assert type_line(app, "k100air").endswith(KEPT)
    app.clock[0] = 1031.0
    app._poll_status()
    assert not disabled(store_btn(app, "k100air"))
    assert type_line(app, "k100air") == "Keyboard · USB · stored: factory effect"
    assert app._keep_connected == {}
    app._store_clicked("k100air")
    assert app.engine.store_requests == [("k100air", True), ("k100air", False)]


def test_a_colour_store_message(make_app):
    app = kb_app(make_app)
    app._store_clicked("k100air")
    finish(app, kb_outcome("stored", found="FFFF00", written=True))
    assert app._status_lbl.cget("text") == "Stored #FFFF00 on K100 RGB AIR" + WAIT
    assert type_line(app, "k100air") == "Keyboard · USB · stored: #FFFF00" + KEPT


@pytest.mark.parametrize("found, note, holds", [
    ("factory", "stored: factory effect", "the factory effect"),
    ("other", "stored: other effect", "an effect this app did not store"),
    ("unrecognised", "stored: unrecognised effect", "an effect this app cannot replace"),
    ("00ff00", "stored: #00FF00", "#00FF00"),
])
def test_read_outcomes_set_the_note(make_app, found, note, holds):
    app = kb_app(make_app, stored={"k100air": "123456"})
    app._store_menu("k100air").invoke(2)
    finish(app, kb_outcome("read", action="read", found=found))
    assert type_line(app, "k100air") == "Keyboard · USB · " + note
    assert app._status_lbl.cget("text") == f"K100 RGB AIR holds {holds}"
    assert not disabled(store_btn(app, "k100air")) and app._keep_connected == {}


def test_the_new_note_values_from_the_config(make_app):
    app = kb_app(make_app, stored={"k100air": "unrecognised", "lnp": "factory"})
    assert type_line(app, "k100air") == "Keyboard · USB · stored: unrecognised effect"
    assert type_line(app, "lnp") == "Controller · 2 channels · stored: factory effect"
    app = kb_app(make_app, stored={"k100air": "other"}, wireless=True)
    assert type_line(app, "k100air-wl") == "Keyboard · Wireless · stored: other effect"


def test_a_refusal_without_found_leaves_the_note(make_app):
    app = kb_app(make_app, stored={"k100air": "00FF00"})
    app._store_clicked("k100air")
    finish(app, kb_outcome("refused", error="close other RGB software first (found: otherrgb.exe)"))
    assert type_line(app, "k100air") == "Keyboard · USB · stored: #00FF00"
    assert app.cfg["stored"] == {"k100air": "00FF00"}
    assert app._status_lbl.cget("text") == (
        "Could not store on K100 RGB AIR: close other RGB software first (found: otherrgb.exe). Nothing was written")
    assert not disabled(store_btn(app, "k100air")) and app._keep_connected == {}


def test_a_refusal_after_reading_sets_the_note(make_app):
    app = kb_app(make_app, stored={"k100air": "00FF00"})
    app._store_clicked("k100air")
    finish(app, kb_outcome("refused", found="unrecognised",
                           error="it holds an effect of a kind this app cannot replace"))
    assert type_line(app, "k100air") == "Keyboard · USB · stored: unrecognised effect"
    assert app._status_lbl.cget("text") == (
        "Could not store on K100 RGB AIR: it holds an effect of a kind this app cannot replace. Nothing was written")


def test_a_refused_read_says_read(make_app):
    app = kb_app(make_app)
    app._store_menu("k100air").invoke(2)
    finish(app, kb_outcome("refused", action="read", error="the keyboard did not answer"))
    assert app._status_lbl.cget("text") == (
        "Could not read what is stored on K100 RGB AIR: the keyboard did not answer. Nothing was written")


def test_a_reason_that_says_nothing_was_written_is_not_repeated(make_app):
    app = kb_app(make_app)
    app._store_clicked("k100air")
    finish(app, kb_outcome("refused", error="the keyboard took too long; nothing was written"))
    assert app._status_lbl.cget("text") == (
        "Could not store on K100 RGB AIR: the keyboard took too long; nothing was written")


@pytest.mark.parametrize("verdict, action, found, written, error, message, note", [
    ("already holds", "store", "004DFF", False, None,
     "K100 RGB AIR already holds #004DFF; nothing written", "stored: #004DFF"),
    ("already holds", "factory", "factory", False, None,
     "K100 RGB AIR already holds the factory effect; nothing written", "stored: factory effect"),
    ("stored, not confirmed", "store", "FFFF00", True, None,
     "K100 RGB AIR now holds #FFFF00, but did not report the store as done. Use Read what is stored to check" + WAIT,
     "stored: #FFFF00" + KEPT),
    ("stored, not confirmed", "factory", "factory", True, None,
     "K100 RGB AIR now holds the factory effect, but did not report the store as done. Use Read what is stored to "
     "check" + WAIT, "stored: factory effect" + KEPT),
    ("refused by keyboard", "store", "004DFF", True, None,
     "K100 RGB AIR refused the store; nothing changed" + WAIT, "stored: #004DFF" + KEPT),
    ("not taken", "store", "004DFF", True, None,
     "K100 RGB AIR did not take the store; nothing changed" + WAIT, "stored: #004DFF" + KEPT),
    ("changed", "store", "other", True, None,
     "K100 RGB AIR now holds something other than what was sent. See the README, section K100 RGB AIR keyboard"
     + WAIT, "stored: other effect" + KEPT),
    ("not verified", "store", "unknown", True, None,
     "Could not check what K100 RGB AIR holds now. See the README, section K100 RGB AIR keyboard" + WAIT,
     "stored: unknown" + KEPT),
    ("not verified", "factory", "unknown", True, "internal error",
     "Could not check what K100 RGB AIR holds now. See the README, section K100 RGB AIR keyboard" + WAIT,
     "stored: unknown" + KEPT),
    ("something new", "store", None, True, "something new",
     "Could not store on K100 RGB AIR: something new" + WAIT, "stored: unknown" + KEPT),
    ("something new", "store", None, False, "something new",
     "Could not store on K100 RGB AIR: something new", "stored: #123456"),
])
def test_keyboard_outcome_messages(make_app, verdict, action, found, written, error, message, note):
    app = kb_app(make_app, stored={"k100air": "123456"})
    app._store_clicked("k100air")
    finish(app, kb_outcome(verdict, action=action, found=found, written=written, error=error))
    assert app._status_lbl.cget("text") == message
    assert type_line(app, "k100air") == "Keyboard · USB · " + note
    assert disabled(store_btn(app, "k100air")) is written


def test_a_failed_put_back_is_added_to_the_keyboard_message(make_app):
    app = kb_app(make_app)
    app._store_clicked("k100air")
    finish(app, kb_outcome("stored", found="FFFF00", written=True, restore_failed=True))
    assert app._status_lbl.cget("text") == (
        "Stored #FFFF00 on K100 RGB AIR" + WAIT + " (could not return to the app's colour)")


def test_an_early_refusal_of_a_keyboard_request_names_the_keyboard(make_app):
    """Refusals made before the engine knows the request is for the keyboard carry no verdict."""
    app = kb_app(make_app, stored={"k100air": "00FF00"})
    app._store_clicked("k100air")
    o = outcome("k100air", ok=False, attempted=False, error="the keyboard is not connected")
    o.update(label="k100air", action=None, verdict=None, written=None, found=None, other_sha256=None,
             copy_path=None, wait_s=0)
    finish(app, o)
    assert app._status_lbl.cget("text") == (
        "Could not store on K100 RGB AIR: the keyboard is not connected. Nothing was written")
    assert app.cfg["stored"] == {"k100air": "00FF00"}
    assert not disabled(store_btn(app, "k100air"))


@pytest.mark.parametrize("action, rainbow, target", [("store", False, "the colour the row shows"),
                                                     ("factory", True, "the factory effect")])
def test_needs_confirmation_asks_and_yes_sends_the_fingerprint(make_app, action, rainbow, target):
    app = kb_app(make_app, stored={"k100air": "00FF00"})
    if rainbow:
        app._store_menu("k100air").invoke(1)
    else:
        app._store_clicked("k100air")
    notices = show_notices(app)
    finish(app, kb_outcome("needs confirmation", action=action, found="other", other_sha256=H1))
    assert type_line(app, "k100air") == "Keyboard · USB · stored: other effect"
    assert app.cfg["stored"] == {"k100air": "other"}
    assert app.dialogs.calls == []  # asked once the poll has ended
    app.dialogs.answers["askyesno"] = [True]
    flush(app)
    assert len(app.dialogs.calls) == 1
    kind, title, text = app.dialogs.calls[0]
    assert kind == "askyesno" and title == "LeanRGBControl"
    assert text == (f"The keyboard holds an effect this app did not store (fingerprint 1a2b3c4d). "
                    f"Replace it with {target}? The app cannot put it back. A copy is saved in {FOLDER} first.")
    assert H1 not in text and H1[:9] not in text
    assert app.engine.store_requests == [("k100air", rainbow), ("k100air", rainbow)]
    assert app.engine.store_kwargs[-1] == {"replace_sha256": H1}
    assert disabled(store_btn(app, "k100air"))
    assert notices == []
    finish(app, kb_outcome("stored", action=action, found="FFFF00" if not rainbow else "factory", written=True,
                           copy_path=FOLDER + r"\keyboard-effect-20261202-120000.bin"))
    assert "Stored" in app._status_lbl.cget("text")
    flush(app)
    assert len(app.dialogs.calls) == 1


def test_needs_confirmation_no_sends_nothing(make_app):
    app = kb_app(make_app)
    app._store_clicked("k100air")
    notices = show_notices(app)
    finish(app, kb_outcome("needs confirmation", found="other", other_sha256=H1))
    app.dialogs.answers["askyesno"] = [False]
    flush(app)
    assert len(app.dialogs.calls) == 1
    assert app.engine.store_requests == [("k100air", False)]
    assert notices == ["Nothing was written"]
    assert app._storing == {} and not disabled(store_btn(app, "k100air"))


def test_a_changed_effect_asks_again_with_the_new_fingerprint(make_app):
    app = kb_app(make_app)
    app._store_clicked("k100air")
    finish(app, kb_outcome("needs confirmation", found="other", other_sha256=H1))
    app.dialogs.answers["askyesno"] = [True, False]
    flush(app)
    assert app.engine.store_kwargs[-1] == {"replace_sha256": H1}
    finish(app, kb_outcome("needs confirmation", found="other", other_sha256=H2,
                           error="the keyboard's effect changed since you confirmed"))
    flush(app)
    text = app.dialogs.calls[1][2]
    assert text.startswith("The keyboard's effect changed since you confirmed.\n\n")
    assert "(fingerprint 99887766)" in text and "1a2b3c4d" not in text
    assert len(app.engine.store_requests) == 2


def test_yes_after_the_row_became_unusable_sends_nothing(make_app):
    app = kb_app(make_app)
    app._store_clicked("k100air")
    finish(app, kb_outcome("needs confirmation", found="other", other_sha256=H1))
    app.set_mode("onboard")
    notices = show_notices(app)
    app.dialogs.answers["askyesno"] = [True]
    flush(app)
    assert len(app.engine.store_requests) == 1
    assert notices == ["Nothing was written"]


@pytest.mark.parametrize("sha", [None, "1a2b", "x" * 64, 5])
def test_needs_confirmation_without_a_usable_fingerprint_asks_nothing(make_app, sha):
    app = kb_app(make_app)
    app._store_clicked("k100air")
    finish(app, kb_outcome("needs confirmation", found="other", other_sha256=sha))
    flush(app)
    assert app.dialogs.calls == []
    assert app._status_lbl.cget("text") == "Could not store on K100 RGB AIR: needs confirmation. Nothing was written"
    assert len(app.engine.store_requests) == 1


def test_no_confirmation_is_asked_at_quit(make_app, monkeypatch):
    app = kb_app(make_app)
    app._store_clicked("k100air")
    events = quit_app(app, monkeypatch, during_stop=[
        kb_outcome("needs confirmation", found="other", other_sha256=H1)])
    flush(app)
    assert app.dialogs.calls == []
    assert events == ["save", "stop", "save"]
    assert app.saved[-1]["stored"] == {"k100air": "other"}
    assert len(app.engine.store_requests) == 1


def test_the_keyboard_gives_up_at_90_s_not_60(make_app):
    app = kb_app(make_app, stored={"k100air": "00FF00"})
    notices = show_notices(app)
    app._store_clicked("k100air")
    app.clock[0] = 1010.0
    app._poll_status()
    assert notices == ["Still waiting for an answer from K100 RGB AIR…"]
    for second in (60, 75, 89):
        app.clock[0] = 1000.0 + second
        app._poll_status()
        assert disabled(store_btn(app, "k100air")), second
    assert app.clock[0] == 1089.0
    app.clock[0] = 1089.9
    app._poll_status()
    assert disabled(store_btn(app, "k100air"))
    assert len(notices) == 1 and app.saved == []
    assert type_line(app, "k100air") == "Keyboard · USB · stored: #00FF00"
    app.clock[0] = 1090.0
    app._poll_status()
    assert not disabled(store_btn(app, "k100air"))
    assert notices[1:] == ["No result from K100 RGB AIR; what it holds is unknown"]
    assert type_line(app, "k100air") == "Keyboard · USB · stored: unknown"
    assert app.cfg["stored"] == {"k100air": "unknown"}


def test_a_hub_beside_the_keyboard_still_gives_up_at_60_s(make_app):
    app = kb_app(make_app)
    notices = show_notices(app)
    app._store_clicked("lnp")
    app._store_clicked("k100air")
    app.clock[0] = 1010.0
    app._poll_status()
    assert notices == ["Still storing on Lighting Node PRO… · Still waiting for an answer from K100 RGB AIR…"]
    app.clock[0] = 1060.0
    app._poll_status()
    assert notices[1:] == ["No result from Lighting Node PRO; what it holds is unknown"]
    assert not disabled(store_btn(app, "lnp")) and disabled(store_btn(app, "k100air"))


def test_a_hub_row_never_offers_or_sends_the_keyboard_requests(make_app):
    app = kb_app(make_app)
    popups = []
    app._popup_menu = popups.append
    store_btn(app, "lnp").event_generate("<Button-3>")
    menu = popups[0]
    assert [menu.entrycget(i, "label") for i in range(menu.index("end") + 1)] == [
        "Store current colour on device", "Restore rainbow effect", "About storing…"]
    app._request_store("lnp", read_only=True)  # even if asked, a hub is sent nothing for a read
    assert app.engine.store_requests == [] and app._storing == {}
    menu.invoke(1)
    assert app.engine.store_requests == [("lnp", True)]
    assert app.engine.store_kwargs == [{}]
    finish(app, outcome("lnp", stored="rainbow"))
    finish(app, outcome("lnp", ok=False, attempted=False, error="needs confirmation"))
    flush(app)
    assert app.dialogs.calls == []
    assert app._status_lbl.cget("text") == "Could not store on Lighting Node PRO: needs confirmation"


def early_refusal(error):
    """A refusal made before the engine knew the request was for the keyboard: no verdict, no action."""
    o = outcome("k100air", ok=False, attempted=False, error=error)
    o.update(label="k100air", action=None, verdict=None, written=None, found=None, other_sha256=None,
             copy_path=None, wait_s=0)
    return o


def test_an_early_refusal_of_a_read_says_read(make_app):
    app = kb_app(make_app)
    app._store_menu("k100air").invoke(2)
    assert app._storing["k100air"][1]["read"] is True
    finish(app, early_refusal("the keyboard is not connected"))
    assert app._status_lbl.cget("text") == (
        "Could not read what is stored on K100 RGB AIR: the keyboard is not connected. Nothing was written")
    app._store_clicked("k100air")
    assert app._storing["k100air"][2]["read"] is False
    finish(app, early_refusal("the keyboard is not connected"))
    assert app._status_lbl.cget("text") == (
        "Could not store on K100 RGB AIR: the keyboard is not connected. Nothing was written")


@pytest.mark.parametrize("wait_s", [30, 45])
def test_the_keep_connected_note_and_greying_follow_the_outcomes_wait(make_app, wait_s):
    app = kb_app(make_app, stored={"k100air": "00FF00"})
    app._store_clicked("k100air")
    o = kb_outcome("stored", found="FF2000", written=True)
    o["wait_s"] = wait_s
    finish(app, o)
    assert type_line(app, "k100air") == f"Keyboard · USB · stored: #FF2000 · keep connected for {wait_s} s"
    assert app._status_lbl.cget("text") == (
        f"Stored #FF2000 on K100 RGB AIR · wait {wait_s} seconds before unplugging it or switching it off")
    app.clock[0] = 1000.0 + wait_s - 0.1
    app._poll_status()
    assert disabled(store_btn(app, "k100air"))
    assert type_line(app, "k100air").endswith(f"keep connected for {wait_s} s")
    app.clock[0] = 1000.0 + wait_s
    app._poll_status()
    assert not disabled(store_btn(app, "k100air"))
    assert type_line(app, "k100air") == "Keyboard · USB · stored: #FF2000"


def test_the_window_greys_for_30_s_and_shows_the_engines_wait_refusal(make_app):
    app = kb_app(make_app)
    app._store_clicked("k100air")
    finish(app, kb_outcome("stored", found="FF2000", written=True))
    assert disabled(store_btn(app, "k100air"))
    app._store_clicked("k100air")
    assert len(app.engine.store_requests) == 1
    app.clock[0] = 1030.0
    app._poll_status()
    assert not disabled(store_btn(app, "k100air"))
    app._store_clicked("k100air")
    reason = "wait 30 seconds after a store before storing again"
    finish(app, kb_outcome("refused", error=reason))
    assert app._status_lbl.cget("text") == f"Could not store on K100 RGB AIR: {reason}. Nothing was written"
    assert not disabled(store_btn(app, "k100air")) and app._keep_connected == {}


def test_the_confirmation_names_the_engines_copy_folder(make_app):
    app = kb_app(make_app)
    app.engine.copy_folder = r"D:\elsewhere\LeanRGBControl"
    app._store_clicked("k100air")
    finish(app, kb_outcome("needs confirmation", found="other", other_sha256=H1))
    app.dialogs.answers["askyesno"] = [False]
    flush(app)
    assert r"A copy is saved in D:\elsewhere\LeanRGBControl first." in app.dialogs.calls[0][2]


def _confirmation_waiting(make_app, **changes):
    app = kb_app(make_app, **changes)
    app._store_clicked("k100air")
    finish(app, kb_outcome("needs confirmation", found="other", other_sha256=H1))
    return app


def test_black_at_the_moment_of_yes_asks_the_black_question(make_app):
    app = _confirmation_waiting(make_app)
    app.set_mode("off")                     # the colour after brightness is now black
    notices = show_notices(app)
    app.dialogs.answers["askyesno"] = [True, False]
    flush(app)
    assert len(app.dialogs.calls) == 2 and "is black" in app.dialogs.calls[1][2]
    assert app.dialogs.calls[1][2] == (
        "The colour to store on K100 RGB AIR is black.\n\n"
        "The device will stay dark whenever this app is not running, which can look like a fault.\n\n"
        "Store black anyway?")
    assert len(app.engine.store_requests) == 1
    assert notices == ["Nothing was written"]

    app = _confirmation_waiting(make_app)
    app.set_brightness(None, 0)
    app.dialogs.answers["askyesno"] = [True, True]
    flush(app)
    assert len(app.dialogs.calls) == 2 and "is black" in app.dialogs.calls[1][2]
    assert app.engine.store_requests[-1] == ("k100air", False)
    assert app.engine.store_kwargs[-1] == {"replace_sha256": H1}


def test_no_black_question_for_the_factory_effect_or_a_colour(make_app):
    app = _confirmation_waiting(make_app)
    app.dialogs.answers["askyesno"] = [True]
    flush(app)
    assert len(app.dialogs.calls) == 1
    assert app.engine.store_kwargs[-1] == {"replace_sha256": H1}

    app = kb_app(make_app, mode="off")
    app._store_menu("k100air").invoke(1)
    finish(app, kb_outcome("needs confirmation", action="factory", found="other", other_sha256=H1))
    app.dialogs.answers["askyesno"] = [True]
    flush(app)
    assert len(app.dialogs.calls) == 1
    assert app.engine.store_requests[-1] == ("k100air", True)


@pytest.mark.parametrize("answer", [True, False])
def test_quit_while_the_confirmation_is_open_sends_and_shows_nothing(make_app, answer):
    app = _confirmation_waiting(make_app)
    notices = show_notices(app)

    def ask(title=None, message=None, **kw):
        app.dialogs.calls.append(("askyesno", title, message))
        app._quitting = True
        return answer
    app.dialogs.askyesno = ask
    flush(app)
    assert len(app.dialogs.calls) == 1
    assert len(app.engine.store_requests) == 1
    assert notices == []


@pytest.mark.parametrize("change", ["gone", "cable", "hub"])
def test_rows_rebuilt_before_yes_send_nothing(make_app, change):
    app = _confirmation_waiting(make_app)
    notices = show_notices(app)

    def ask(title=None, message=None, **kw):
        app.dialogs.calls.append(("askyesno", title, message))
        if change == "gone":
            app.engine.devices = [d for d in app.engine.devices if d[0] != "k100air"]
        elif change == "cable":
            app.engine.keyboards, app.engine.cable = set(), {"k100air"}
        else:
            app.engine.keyboards = set()
        app._refresh(rebuild_rows=True)
        return True
    app.dialogs.askyesno = ask
    flush(app)
    assert len(app.engine.store_requests) == 1
    assert notices == ["Nothing was written"]


def test_the_rows_take_their_kinds_from_one_engine_call(make_app):
    app = kb_app(make_app)
    for name in ("storable", "cable_only", "keyboard_keys"):
        setattr(app.engine, name, lambda: pytest.fail("the rows read the kinds from store_kinds"))
    app.engine.keyboards = set()
    app._refresh(rebuild_rows=True)
    assert app._rows["k100air"]["store_kind"] == "hub"
    app.engine.keyboards, app.engine.can_store, app.engine.cable = set(), {"lnp"}, {"k100air"}
    app._refresh(rebuild_rows=True)
    assert app._rows["k100air"]["store_kind"] == "cable"
    app.engine.keyboards, app.engine.can_store, app.engine.cable = {"k100air"}, {"k100air", "lnp"}, set()
    app._refresh(rebuild_rows=True)
    assert app._rows["k100air"]["store_kind"] == "keyboard" and app._rows["lnp"]["store_kind"] == "hub"


# The names a user or Windows sees

def test_the_window_title_is_the_app_name(make_app):
    app = make_app()
    assert app.root.title() == "LeanRGBControl"


class IconRecorder:
    """Stands in for pystray.Icon: records what it was given, shows nothing."""
    made = []

    def __init__(self, name, icon=None, title=None, menu=None):
        self.name, self.icon, self.title, self.menu = name, icon, title, menu
        IconRecorder.made.append(self)

    def run_detached(self):
        pass

    def update_menu(self):
        pass


def test_the_tray_icon_carries_the_app_name(make_app, monkeypatch):
    app = make_app()
    monkeypatch.setattr(IconRecorder, "made", [])
    monkeypatch.setattr(ui.pystray, "Icon", IconRecorder)
    app._start_tray()
    assert [(icon.name, icon.title) for icon in IconRecorder.made] == [("LeanRGBControl", "LeanRGBControl")]
    app._update_tray()
    assert app.icon.title == f"LeanRGBControl · #{app.cfg['color']}"


def test_the_taskbar_id_is_the_app_and_no_user():
    assert ui.APP_USER_MODEL_ID == "LeanRGBControl.Tray"
    assert len(ui.APP_USER_MODEL_ID.split(".")) == 2


def _raises(*args, **kwargs):
    raise AssertionError("built on a refusal")


@pytest.mark.parametrize("answer, text", [
    (("unsure", False), "LeanRGBControl could not check whether another copy is running, and did not start."),
    (("second", False), "LeanRGBControl, or one of its tools, is already running. Stop it first."),
])
def test_ui_run_refuses(monkeypatch, answer, text):
    kinds = {"unsure": ui.winutil.UNSURE, "second": ui.winutil.SECOND}
    boxes = []
    monkeypatch.setattr(ui.winutil, "single_instance", lambda on_show: (kinds[answer[0]], answer[1]))
    monkeypatch.setattr(ui.winutil, "message_box", lambda title, body, **kwargs: boxes.append((title, body)))
    monkeypatch.setattr(ui, "App", _raises)
    monkeypatch.setattr(ui.tk, "Tk", _raises)
    monkeypatch.setattr(ui.eng, "setup_file_logging", _raises)      # a refused copy opens no log, makes no folder
    assert ui.run() == 1
    assert boxes == [("LeanRGBControl", text)]


def test_ui_run_second_with_a_window_returns_0(monkeypatch):
    boxes = []
    monkeypatch.setattr(ui.winutil, "single_instance", lambda on_show: (ui.winutil.SECOND, True))
    monkeypatch.setattr(ui.winutil, "message_box", lambda title, body, **kwargs: boxes.append((title, body)))
    monkeypatch.setattr(ui, "App", _raises)
    monkeypatch.setattr(ui.tk, "Tk", _raises)
    monkeypatch.setattr(ui.eng, "setup_file_logging", _raises)
    assert ui.run() == 0
    assert boxes == []


def test_ui_run_sets_up_the_log_once_it_is_the_only_copy(monkeypatch):
    import ctypes
    events = []

    class FakeApp:
        def __init__(self):
            events.append("app")

        def run(self, show):
            events.append(("run", show))

    # the two process-wide Windows settings ui.run makes are not for the test process
    monkeypatch.setattr(ctypes.windll.shcore, "SetProcessDpiAwareness", lambda value: events.append("dpi"))
    monkeypatch.setattr(ctypes.windll.shell32, "SetCurrentProcessExplicitAppUserModelID",
                        lambda app_id: events.append(("id", app_id)))
    monkeypatch.setattr(ui.winutil, "single_instance", lambda on_show: events.append("guard") or (ui.winutil.FIRST, False))
    monkeypatch.setattr(ui.eng, "setup_file_logging", lambda: events.append("log"))
    monkeypatch.setattr(ui, "App", FakeApp)
    assert ui.run(show=True) == 0
    assert events == ["guard", "log", "dpi", ("id", "LeanRGBControl.Tray"), "app", ("run", True)]
