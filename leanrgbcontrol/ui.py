"""Tray icon + settings window. Runs in the same process as the device engine."""
import logging
import re
import threading
import time
import tkinter as tk
from tkinter import colorchooser, messagebox, simpledialog, ttk

import pystray
from PIL import ImageTk

from . import engine as eng
from . import hidutil, names, presets, winutil
from .icon import make_icon
from .k100_store import (ALREADY, CHANGED, NEEDS_CONFIRMATION, NOT_TAKEN, NOT_VERIFIED, READ, REFUSED, REJECTED,
                         STORED, UNCONFIRMED)

log = logging.getLogger(__name__)

APP_USER_MODEL_ID = f"{names.APP_NAME}.Tray"  # own taskbar identity; no user name in it

DARK = {"bg": "#202020", "fg": "#f2f2f2", "field": "#2b2b2b", "border": "#4a4a4a", "dim": "#8a8a8a", "accent": "#4d8dff", "trough": "#3a3a3a"}
LIGHT = {"bg": "#f0f0f0", "fg": "#000000", "field": "#ffffff", "border": "#adadad", "dim": "#6b6b6b", "accent": "#0078d4", "trough": "#d0d0d0"}


def _hex(c):
    return "#" + c.lstrip("#").upper()


NOTICE_SECONDS = 5  # how long a notice keeps the status line before the normal text returns
STORE_WAITING_NOTICE_SECONDS = 10  # a store with no outcome after this long gets a "still storing" notice
STORE_GIVE_UP_SECONDS = 60  # a store with no outcome after this long is given up: stored "unknown", Store back on

STORE_EXPLANATION = (
    "Store writes the colour into the device's own memory, so the device shows it whenever "
    "this app is not running.\n\n"
    "• It replaces whatever effect is stored on the device now.\n"
    "• What is stored cannot be read back. The only undo is storing something else.\n"
    "• The memory can be written a limited number of times. Store when the colour is settled, "
    "not constantly.\n"
    "• To put the rainbow effect back, right-click Store and choose \"Restore rainbow effect\"."
)

# the K100 RGB AIR by cable stores its own effect; on the receiver it cannot store at all
KEYBOARD_STORE_GIVE_UP_SECONDS = 90  # the keyboard's store can take far longer than a hub's
CABLE_NOTICE = "Connect the K100 RGB AIR by its USB cable to store on it. Nothing was written."
NOTHING_WRITTEN = "Nothing was written"
SEE_README = "See the README, section K100 RGB AIR keyboard"
KEYBOARD_STORE_EXPLANATION = (
    "Store writes the colour into the keyboard's own memory, so it shows it whenever this app is not running.\n\n"
    "• Close other RGB software first.\n"
    "• It works only while the keyboard is connected by its USB cable.\n"
    "• It replaces the lighting effect stored on the keyboard.\n"
    "• Keep the keyboard connected and switched on for 30 seconds after a store.\n"
    "• The memory can be written a limited number of times. Store when the colour is settled.\n"
    "• To undo, right-click Store and choose \"Restore factory effect\"."
)
_HUB, _KEYBOARD, _CABLE = "hub", "keyboard", "cable"  # what a row's Store button does
_NOTES = {"rainbow": "rainbow", "unknown": "unknown", "factory": "factory effect", "other": "other effect",
          "unrecognised": "unrecognised effect"}


def _menu_text(name):
    """A name as a tray menu label: Windows takes a single & as a shortcut marker."""
    return name.replace("&", "&&")


def _valid_hex(text):
    try:
        hidutil.parse_color(text)
        return True
    except ValueError:
        return False


def _is_rrggbb(value):
    return isinstance(value, str) and re.fullmatch(r"[0-9A-Fa-f]{6}", value) is not None


def _is_sha256(value):
    return isinstance(value, str) and re.fullmatch(r"[0-9a-fA-F]{64}", value) is not None


def _black_question(label):
    return (f"The colour to store on {label} is black.\n\n"
            "The device will stay dark whenever this app is not running, which can look like a fault.\n\n"
            "Store black anyway?")


def _effect_text(found):
    """What the keyboard holds, in words, from an outcome's `found` value."""
    if _is_rrggbb(found):
        return _hex(found)
    return {"factory": "the factory effect", "other": "an effect this app did not store",
            "unrecognised": "an effect this app cannot replace"}.get(found, "an unknown effect")


class App:
    def __init__(self):
        self.cfg = eng.load_config()
        self.engine = eng.Engine(on_status=self._status_from_engine)
        self.root = tk.Tk()
        self.root.withdraw()
        self.theme = LIGHT if winutil.apps_use_light_theme() else DARK
        self._save_job = None
        self._status = {}
        self._rows = {}
        self._building = False
        # setup at launch or when the active preset was loaded or saved; marks edits to an old-form preset.
        # Taken before any row is built, so default entries for attached devices are not in it.
        self._baseline = self._setup_snapshot()
        self._notice = None  # (text, time shown): a message the status poll must not overwrite at once
        # stores waiting for their outcome: key -> {request number: {"sent": time, "label": row label,
        # "noticed": "still storing" shown}}; a key is here only while it has a request outstanding.
        # Kept here because rows are rebuilt.
        self._storing = {}
        # row key -> (monotonic time until which the keyboard is to stay connected after a store that
        # wrote, the outcome's wait_s): its Store is greyed and its note says so until then
        self._keep_connected = {}
        self._quitting = False  # no question is asked once quitting has begun
        self._store_popup = None  # the last right-click menu, destroyed when the next one is made
        self.icon = None

    def _now(self):
        return time.monotonic()

    def _show_notice(self, text):
        """Show text on the status line for NOTICE_SECONDS, over the normal status."""
        self._notice = (text, self._now())
        self._status_lbl.configure(text=text)

    def _setup_snapshot(self):
        """presets.snapshot without leftover wireless entries: those are never read, so never stored."""
        snap = presets.snapshot(self.cfg)
        snap["devices"] = {k: v for k, v in snap["devices"].items() if eng.settings_key(k) == k}
        return snap

    # ---------------------------------------------------------------- lifecycle
    def run(self, show=False):
        self._style()
        self._build_window()
        self.engine.start(self.cfg)
        self._start_tray()
        self.root.after(1000, self._poll_status)
        if show:
            self.show()
        self.root.mainloop()

    def quit(self):
        self._quitting = True
        try:
            if self.icon:
                self.icon.stop()
        finally:
            self._flush_save()  # settings are saved whether or not the engine stops cleanly
            self.engine.stop()
            try:
                self._record_stores_at_quit()
            except Exception:
                log.exception("could not record stores at quit")
            self.root.after(0, self.root.destroy)

    # ---------------------------------------------------------------- config changes
    def changed(self, rebuild_rows=False):
        """Called on every edit: apply live, save shortly after, refresh UI + tray."""
        self.engine.apply(self.cfg)
        if self._save_job:
            self.root.after_cancel(self._save_job)
        self._save_job = self.root.after(400, self._flush_save)
        self._refresh(rebuild_rows)
        self._update_tray()

    def _flush_save(self):
        """Write the config now; True if it was written. A failure is logged only."""
        self._save_job = None
        try:
            eng.save_config(self.cfg)
        except OSError as exc:
            log.warning("could not save config: %s", exc)
            return False
        return True

    def _save_now(self):
        """Write the config now, in place of a delayed save that may be waiting; True if written."""
        if self._save_job:
            self.root.after_cancel(self._save_job)
        return self._flush_save()

    def _dev_cfg(self, key):
        return self.cfg["devices"].setdefault(eng.settings_key(key), {"color": self.cfg["color"], "brightness": 100})

    def set_all_colour(self, hexcol):
        """'Use this colour instead' (tray quick colours): also drops the active preset."""
        self.cfg["active_preset"] = None
        self._baseline = None
        self._set_shared_colour(hexcol)

    def _set_shared_colour(self, hexcol):
        """A colour edit in the window: the active preset stays selected."""
        self.cfg["color"] = hexcol.lstrip("#").upper()
        self.cfg["sync"] = True
        self.cfg["mode"] = "colour"
        self.changed()

    # ---------------------------------------------------------------- presets
    def _active_preset(self):
        """The active preset's name, or None unless it names a usable preset."""
        name = self.cfg.get("active_preset")
        if isinstance(name, str) and presets.is_usable(self.cfg["presets"].get(name)):
            return name
        return None

    def load_preset(self, name):
        # an early return still refreshes: the box may already show the picked name
        if name not in self.cfg["presets"]:
            self._refresh()
            return
        value = self.cfg["presets"][name]
        if not presets.is_usable(value):
            self._show_notice(f"Preset '{name}' is unusable (check config.json)")
            self._refresh()
            return
        presets.apply(self.cfg, value)
        self.cfg["active_preset"] = name
        self._baseline = self._setup_snapshot()
        self.changed(rebuild_rows=True)

    def preset_dirty(self):
        """True when the current setup differs from what the active preset stores (the dot)."""
        name = self._active_preset()
        if name is None:
            return False
        value = self.cfg["presets"][name]
        if not presets.matches(self.cfg, value):
            return True
        return not presets.is_full(value) and self._baseline is not None and self._changed_since_baseline()

    def _changed_since_baseline(self):
        """Any edit since the baseline was taken; a device the baseline does not list is not compared."""
        now = self._setup_snapshot()
        base = self._baseline
        if any(now[k] != base[k] for k in ("color", "sync", "brightness")):
            return True
        return any(now["devices"].get(key) != entry for key, entry in base["devices"].items())

    def save_active_preset(self):
        name = self._active_preset()
        if name is not None:
            self._store_preset(name)

    def _store_preset(self, name):
        """Write the current setup into preset `name`, make it active and save the config now."""
        self.cfg["presets"][name] = self._setup_snapshot()
        self.cfg["active_preset"] = name
        self._baseline = self._setup_snapshot()
        if not self._save_now():
            self._show_notice("Could not save config.json")
        self._refresh()
        self._update_tray()

    def set_mode(self, mode):
        self.cfg["mode"] = mode
        self.changed()

    def toggle_autostart(self, enabled=None):
        if enabled is None:
            enabled = not winutil.autostart_enabled()
        try:
            winutil.set_autostart(enabled)
        except RuntimeError as exc:
            messagebox.showerror(names.APP_NAME, f"Could not change Start with Windows:\n{exc}")
        self._autostart_var.set(winutil.autostart_enabled())
        self._update_tray()

    def _copy_autostart(self):
        self._autostart_on = self._autostart_var.get()

    # ---------------------------------------------------------------- styling
    def _style(self):
        t = self.theme
        self.root.configure(bg=t["bg"])
        s = ttk.Style(self.root)
        s.theme_use("clam")
        s.configure(".", background=t["bg"], foreground=t["fg"], fieldbackground=t["field"], bordercolor=t["border"],
                    lightcolor=t["bg"], darkcolor=t["bg"], troughcolor=t["trough"], focuscolor=t["accent"], font=("Segoe UI", 9))
        s.configure("TLabelframe", background=t["bg"], bordercolor=t["border"])
        s.configure("TLabelframe.Label", background=t["bg"], foreground=t["fg"])
        s.configure("Dim.TLabel", foreground=t["dim"], font=("Segoe UI", 8))
        s.configure("Status.TLabel", foreground=t["dim"], font=("Segoe UI", 8))
        s.configure("TButton", background=t["field"], foreground=t["fg"], padding=(10, 3))
        s.map("TButton", background=[("active", t["trough"])], bordercolor=[("focus", t["accent"])])
        s.configure("Quick.TButton", padding=(2, 1), width=3)
        s.map("Quick.TButton", background=[("disabled", t["bg"]), ("active", t["trough"])],
              foreground=[("disabled", t["dim"])])
        s.configure("TEntry", fieldbackground=t["field"], foreground=t["fg"], insertcolor=t["fg"])
        s.configure("TCombobox", fieldbackground=t["field"], background=t["field"], foreground=t["fg"], arrowcolor=t["fg"])
        s.map("TCombobox", fieldbackground=[("readonly", t["field"])], foreground=[("readonly", t["fg"])],
              selectbackground=[("readonly", t["field"])], selectforeground=[("readonly", t["fg"])])
        for w in ("TCheckbutton", "TRadiobutton"):
            s.configure(w, background=t["bg"], foreground=t["fg"], indicatorbackground=t["field"], indicatorforeground=t["fg"])
            s.map(w, background=[("active", t["bg"])], foreground=[("disabled", t["dim"])],
                  indicatorbackground=[("selected", t["accent"]), ("active", t["field"])])
        s.configure("Horizontal.TScale", background=t["bg"], troughcolor=t["trough"])
        s.map("TLabel", foreground=[("disabled", t["dim"])], background=[("disabled", t["bg"])])
        s.map("Dim.TLabel", foreground=[("disabled", t["dim"])], background=[("disabled", t["bg"])])
        s.map("TEntry", foreground=[("disabled", t["dim"])], fieldbackground=[("disabled", t["bg"])])
        s.map("Horizontal.TScale", background=[("disabled", t["bg"])])
        self.root.option_add("*TCombobox*Listbox.background", t["field"])
        self.root.option_add("*TCombobox*Listbox.foreground", t["fg"])
        self.root.option_add("*TCombobox*Listbox.selectBackground", t["accent"])

    def _swatch(self, parent, colour, on_click, size=24):
        sw = tk.Frame(parent, width=size, height=size, bg=_hex(colour), highlightthickness=1,
                      highlightbackground=self.theme["border"], cursor="hand2")
        sw.bind("<Button-1>", lambda e: on_click())
        return sw

    # ---------------------------------------------------------------- window
    def _build_window(self):
        r = self.root
        r.title(names.APP_NAME)
        self._update_window_icon()
        r.resizable(False, False)
        r.protocol("WM_DELETE_WINDOW", self.hide)
        pad = {"padx": 10, "pady": (8, 0)}

        # Preset
        pf = ttk.Labelframe(r, text="Preset", padding=8)
        pf.pack(fill="x", **pad)
        self._preset_var = tk.StringVar()
        self._preset_box = ttk.Combobox(pf, textvariable=self._preset_var, state="readonly", width=26)
        self._preset_box.pack(side="left")
        self._preset_box.bind("<<ComboboxSelected>>", lambda e: self._on_preset_selected())
        # the wheel would step through the list and load a preset, dropping unsaved changes
        self._preset_box.bind("<MouseWheel>", lambda e: "break")
        ttk.Button(pf, text="Delete", command=self._delete_preset).pack(side="right")
        ttk.Button(pf, text="Save as…", command=self._save_preset).pack(side="right", padx=(0, 6))
        self._save_btn = ttk.Button(pf, text="Save", command=self.save_active_preset)
        self._save_btn.pack(side="right", padx=(0, 6))

        # All devices
        af = ttk.Labelframe(r, text="All devices", padding=8)
        af.pack(fill="x", **pad)
        self._all_frame = af
        self._sync_var = tk.BooleanVar()
        ttk.Checkbutton(af, text="Same colour for all devices", variable=self._sync_var,
                        command=self._on_sync).grid(row=0, column=0, columnspan=4, sticky="w")
        self._all_swatch = self._swatch(af, self.cfg["color"], self._pick_all)
        self._all_swatch.grid(row=1, column=0, pady=(6, 0), sticky="w")
        self._all_hex = tk.StringVar()
        e = ttk.Entry(af, textvariable=self._all_hex, width=9, font=("Consolas", 9))
        e.grid(row=1, column=1, padx=(8, 0), pady=(6, 0))
        e.bind("<Return>", lambda ev: self._hex_entered(self._all_hex.get(), None))
        e.bind("<FocusOut>", lambda ev: self._hex_entered(self._all_hex.get(), None))
        ttk.Label(af, text="Brightness").grid(row=1, column=2, padx=(24, 6), pady=(6, 0), sticky="e")
        self._bright_var = tk.IntVar()
        self._bright_lbl = ttk.Label(af, width=5)
        ttk.Scale(af, from_=0, to=100, variable=self._bright_var, length=150,
                  command=lambda v: self._on_brightness(None, v)).grid(row=1, column=3, pady=(6, 0))
        self._bright_lbl.grid(row=1, column=4, padx=(6, 0), pady=(6, 0))
        self._all_quick = self._quick_buttons(af, None, row=1, column=5, pady=(6, 0))
        af.columnconfigure(2, weight=1)

        # Devices
        self._dev_frame = ttk.Labelframe(r, text="Devices", padding=8)
        self._dev_frame.pack(fill="x", **pad)

        # Bottom
        bf = ttk.Frame(r, padding=(10, 8))
        bf.pack(fill="x")
        self._mode_var = tk.StringVar()
        for val, txt in (("colour", "Colour"), ("off", "Off"), ("onboard", "Onboard effects")):
            ttk.Radiobutton(bf, text=txt, value=val, variable=self._mode_var,
                            command=lambda: self.set_mode(self._mode_var.get())).pack(side="left", padx=(0, 10))
        self._autostart_var = tk.BooleanVar(value=winutil.autostart_enabled())
        # the tray menu runs on pystray's thread and must not read Tk: it reads this plain copy,
        # which follows every write of the variable (startup, checkbox, toggle_autostart)
        self._autostart_on = self._autostart_var.get()
        self._autostart_var.trace_add("write", lambda *_: self._copy_autostart())
        ttk.Checkbutton(bf, text="Start with Windows", variable=self._autostart_var,
                        command=lambda: self.toggle_autostart(self._autostart_var.get())).pack(side="left", padx=(8, 0))
        ttk.Button(bf, text="Close", command=self.hide).pack(side="right")

        # Status bar
        ttk.Separator(r).pack(fill="x")
        self._status_lbl = ttk.Label(r, style="Status.TLabel", padding=(10, 3))
        self._status_lbl.pack(fill="x")

        self._refresh(rebuild_rows=True)

    def _build_rows(self):
        for w in self._dev_frame.winfo_children():
            w.destroy()
        self._rows = {}
        devs = self.engine.device_list()
        if not devs:
            ttk.Label(self._dev_frame, text="Looking for devices…", style="Dim.TLabel").grid(row=0, column=0, sticky="w")
            return
        # one look at the engine's device list, so a row's kind never mixes two lists
        storable, cable, keyboards = self.engine.store_kinds()
        for i, (key, label, sub) in enumerate(devs):
            d = self._dev_cfg(key)
            sw = self._swatch(self._dev_frame, d["color"], lambda k=key: self._pick_device(k))
            sw.grid(row=i, column=0, pady=4, sticky="w")
            hv = tk.StringVar(value=_hex(d["color"]))
            he = ttk.Entry(self._dev_frame, textvariable=hv, width=9, font=("Consolas", 9))
            he.grid(row=i, column=1, padx=(8, 10))
            he.bind("<Return>", lambda ev, k=key, v=hv: self._hex_entered(v.get(), k))
            he.bind("<FocusOut>", lambda ev, k=key, v=hv: self._hex_entered(v.get(), k))
            nf = ttk.Frame(self._dev_frame)
            nf.grid(row=i, column=2, sticky="w")
            name = ttk.Label(nf, text=label)
            name.pack(anchor="w")
            subl = ttk.Label(nf, text=sub, style="Dim.TLabel")
            subl.pack(anchor="w")
            bv = tk.IntVar(value=presets.shown_brightness(d.get("brightness", 100)))
            bl = ttk.Label(self._dev_frame, text=f"{bv.get()}%", width=5)
            sc = ttk.Scale(self._dev_frame, from_=0, to=100, variable=bv, length=110,
                           command=lambda v, k=key: self._on_brightness(k, v))
            sc.grid(row=i, column=3, padx=(16, 4))
            bl.grid(row=i, column=4)
            quick = self._quick_buttons(self._dev_frame, key, row=i, column=5)
            self._rows[key] = {"swatch": sw, "hex": hv, "entry": he, "name": name, "sub": subl, "scale": sc, "blabel": bl,
                               "bvar": bv, "quick": quick, "label": label, "subtitle": sub}
            if key in storable or key in cable:
                st = ttk.Button(self._dev_frame, text="Store", style="Quick.TButton", width=5, takefocus=False,
                                command=lambda k=key: self._store_clicked(k))
                st.grid(row=i, column=5 + len(quick), padx=(8, 0))
                st.bind("<Button-3>", lambda e, k=key: self._store_right_click(k))
                self._rows[key]["store"] = st
                # a row that needs the cable never sends anything, even should it also report storable
                self._rows[key]["store_kind"] = (_CABLE if key in cable else _KEYBOARD if key in keyboards
                                                 else _HUB)
        self._dev_frame.columnconfigure(2, weight=1)

    def _quick_buttons(self, parent, key, row, column, pady=0):
        """The 0 / 50 / 100 buttons right of a percentage label; key None = overall brightness."""
        buttons = []
        for i, value in enumerate((0, 50, 100)):
            b = ttk.Button(parent, text=str(value), style="Quick.TButton", takefocus=False,
                           command=lambda v=value: self.set_brightness(key, v))
            b.grid(row=row, column=column + i, padx=(8 if i == 0 else 2, 0), pady=pady)
            buttons.append(b)
        return buttons

    def _refresh(self, rebuild_rows=False):
        c = self.cfg
        outer_building = self._building  # a refresh may run inside another one (set_brightness during a refresh)
        self._building = True
        try:
            self._sync_var.set(c["sync"])
            self._all_swatch.configure(bg=_hex(c["color"]))
            if self.root.focus_get() is None or self.root.focus_get().winfo_class() != "TEntry":
                self._all_hex.set(_hex(c["color"]))
            overall = presets.shown_brightness(c["brightness"])
            self._bright_var.set(overall)
            self._bright_lbl.configure(text=f"{overall}%")
            self._mode_var.set(c["mode"])
            if rebuild_rows:
                self._build_rows()
            colour_mode = c["mode"] == "colour"
            per_device = colour_mode and not c["sync"]
            for key, row in self._rows.items():
                d = self._dev_cfg(key)
                shown = c["color"] if c["sync"] else d["color"]
                row["swatch"].configure(bg=_hex(shown), cursor="hand2" if c["mode"] == "colour" else "arrow")
                row["hex"].set(_hex(shown))
                brightness = presets.shown_brightness(d.get("brightness", 100))
                row["bvar"].set(brightness)
                row["blabel"].configure(text=f"{brightness}%")
                # locked colours only lock the hex field; brightness stays usable
                row["entry"].state(["!disabled" if per_device else "disabled"])
                state = "!disabled" if colour_mode else "disabled"
                for w in [row["name"], row["sub"], row["scale"], row["blabel"], *row["quick"]]:
                    w.state([state])
                row["sub"].configure(text=row["subtitle"] + self._stored_note(key))
                if "store" in row:
                    row["store"].state(["!disabled" if self._store_allowed(key) else "disabled"])
            all_state = "!disabled" if colour_mode else "disabled"
            for w in self._all_frame.winfo_children():
                if isinstance(w, ttk.Widget):
                    w.state([all_state])
            # last: building rows may have added device entries the dot compares
            self._preset_box["values"] = list(c["presets"])
            active = self._active_preset()
            dirty = self.preset_dirty()
            self._preset_var.set("" if active is None else active + " •" if dirty else active)
            can_save = active is not None and (dirty or not presets.is_full(c["presets"][active]))
            self._save_btn.state(["!disabled" if can_save else "disabled"])
        finally:
            self._building = outer_building

    # ---------------------------------------------------------------- handlers
    def _pick_all(self):
        if self.cfg["mode"] != "colour":
            return
        res = colorchooser.askcolor(color=_hex(self.cfg["color"]), parent=self.root, title="Colour for all devices")
        if res and res[1]:
            self._set_shared_colour(res[1])

    def _pick_device(self, key):
        if self.cfg["mode"] != "colour":
            return
        d = self._dev_cfg(key)
        current = self.cfg["color"] if self.cfg["sync"] else d["color"]
        res = colorchooser.askcolor(color=_hex(current), parent=self.root, title="Device colour")
        if res and res[1]:
            self._set_device_colour(key, res[1])

    def _set_device_colour(self, key, hexcol):
        if self.cfg["sync"]:
            self._unlock_colours()
        self._dev_cfg(key)["color"] = hexcol.lstrip("#").upper()
        self.changed()

    def _unlock_colours(self):
        """Leave locked colours: every device the config knows, attached or not, starts from the shared colour."""
        for k in self._rows:
            self._dev_cfg(k)
        for key, entry in self.cfg["devices"].items():
            # a leftover wireless entry is never read; leave it as it is
            if isinstance(entry, dict) and eng.settings_key(key) == key:
                entry["color"] = self.cfg["color"]
        self.cfg["sync"] = False

    def _hex_entered(self, text, key):
        if self._building or not _valid_hex(text):
            return
        hexcol = text.lstrip("#").upper()
        if key is None:
            if hexcol != self.cfg["color"]:
                self._set_shared_colour(hexcol)
        elif hexcol != self._dev_cfg(key)["color"] or self.cfg["sync"]:
            if not self.cfg["sync"] or hexcol != self.cfg["color"]:
                self._set_device_colour(key, hexcol)

    def _on_sync(self):
        if self._building:
            return
        if self._sync_var.get():
            self.cfg["sync"] = True
        else:
            self._unlock_colours()
        self.changed()

    def _on_brightness(self, key, value):
        """A slider moved (key None = overall)."""
        if self._building:
            return
        self.set_brightness(key, int(float(value)))

    def set_brightness(self, key, value):
        """Set the overall (key None) or a device's brightness; slider, percentage and config agree after."""
        if key is None:
            if value == presets.shown_brightness(self.cfg["brightness"]):
                return
            self.cfg["brightness"] = value
            self._bright_var.set(value)
            self._bright_lbl.configure(text=f"{value}%")
        else:
            # read without _dev_cfg: an unchanged value must not create a config entry
            entry = self.cfg["devices"].get(eng.settings_key(key))
            current = entry.get("brightness", 100) if isinstance(entry, dict) else 100
            if value == presets.shown_brightness(current):
                return
            self._dev_cfg(key)["brightness"] = value
            row = self._rows.get(key)
            if row:
                row["bvar"].set(value)
                row["blabel"].configure(text=f"{value}%")
        self.changed()

    def _on_preset_selected(self):
        # Tk has already put the chosen name in the box; it is looked up through the box's
        # position in the list of names
        index = self._preset_box.current()
        names = list(self.cfg["presets"])
        if 0 <= index < len(names):
            self.load_preset(names[index])

    def _save_preset(self):
        name = simpledialog.askstring("Save preset", "Preset name:", parent=self.root)
        name = (name or "").strip()
        if not name:
            return
        if len(name) > 40:
            messagebox.showerror(names.APP_NAME, "Preset names can be at most 40 characters.")
            return
        existing = next((n for n in self.cfg["presets"] if n.casefold() == name.casefold()), None)
        if existing is not None:
            if not messagebox.askyesno(names.APP_NAME, f"Replace preset '{existing}'?"):
                return
            name = existing
        self._store_preset(name)

    def _delete_preset(self):
        name = self._active_preset()
        if name is not None and messagebox.askyesno(names.APP_NAME, f"Delete preset '{name}'?"):
            del self.cfg["presets"][name]
            self.cfg["active_preset"] = None
            self._baseline = None
            self.changed()

    # ---------------------------------------------------------------- storing on a device
    def _store_allowed(self, key):
        """The Store button's own rule: a row that can store, not in Onboard mode, no store in progress,
        and not while the keyboard is to stay connected after a store."""
        row = self._rows.get(key)
        return (row is not None and "store" in row and self.cfg["mode"] != "onboard"
                and key not in self._storing and self._now() >= self._keep_connected.get(key, (0, 0))[0])

    def _store_kind(self, key):
        row = self._rows.get(key)
        return row.get("store_kind", _HUB) if row is not None else None

    def _stored_note(self, key):
        """' · stored: …' for the type line, from what config.json says this app last stored or read
        there; then the keep-connected note while it applies."""
        stored = self.cfg.get("stored")
        value = stored.get(eng.settings_key(key)) if isinstance(stored, dict) else None
        note = ""
        if isinstance(value, str) and value in _NOTES:
            note = f" · stored: {_NOTES[value]}"
        elif _is_rrggbb(value):
            note = f" · stored: {_hex(value)}"
        until, seconds = self._keep_connected.get(key, (0, 0))
        if self._now() < until:
            note += f" · keep connected for {seconds:g} s"
        return note

    def _store_clicked(self, key):
        if self._store_kind(key) == _CABLE:
            if self._store_allowed(key):
                self._show_notice(CABLE_NOTICE)
            return
        self._request_store(key)

    def _store_right_click(self, key):
        if self._store_allowed(key):
            if self._store_kind(key) == _CABLE:
                self._show_notice(CABLE_NOTICE)
            else:
                self._popup_menu(self._store_menu(key))

    def _store_menu(self, key):
        if self._store_popup is not None:
            self._store_popup.destroy()
        menu = tk.Menu(self.root, tearoff=False)
        if self._store_kind(key) == _KEYBOARD:
            menu.add_command(label="Store current colour on keyboard", command=lambda: self._request_store(key))
            menu.add_command(label="Restore factory effect", command=lambda: self._request_store(key, rainbow=True))
            menu.add_command(label="Read what is stored", command=lambda: self._request_store(key, read_only=True))
            menu.add_command(label="About storing on the keyboard…", command=self._about_keyboard_storing)
        else:
            menu.add_command(label="Store current colour on device", command=lambda: self._request_store(key))
            menu.add_command(label="Restore rainbow effect", command=lambda: self._request_store(key, rainbow=True))
            menu.add_command(label="About storing…", command=self._about_storing)
        self._store_popup = menu
        return menu

    def _popup_menu(self, menu):
        x, y = self.root.winfo_pointerxy()
        try:
            menu.tk_popup(x, y)
        finally:
            menu.grab_release()

    def _about_storing(self):
        messagebox.showinfo(names.APP_NAME, STORE_EXPLANATION)

    def _about_keyboard_storing(self):
        messagebox.showinfo(names.APP_NAME, KEYBOARD_STORE_EXPLANATION)

    def _request_store(self, key, rainbow=False, read_only=False):
        """Ask the engine to store on `key`, only ever as the direct result of the user's click.

        On the keyboard's row `rainbow` is the factory effect and `read_only` reads what is stored;
        a hub's row never sends `read_only`."""
        if not self._store_allowed(key):
            return
        kind = self._store_kind(key)
        keyboard = kind == _KEYBOARD
        if kind == _CABLE or (read_only and not keyboard):
            return  # nothing is ever sent for a row that needs the cable; only the keyboard is read
        label = self._rows[key]["label"]
        flag, text = (("keyboard_store_explained", KEYBOARD_STORE_EXPLANATION) if keyboard
                      else ("store_explained", STORE_EXPLANATION))
        if not read_only and self.cfg.get(flag) is not True:
            if not messagebox.askokcancel(names.APP_NAME, text):
                return
            self.cfg[flag] = True
            self._save_now()
        if not rainbow and not read_only and self._is_black(key):
            if not messagebox.askyesno(names.APP_NAME, _black_question(label)):
                return
        # a dialog lets other events run: the mode or the rows may have changed meanwhile
        if not self._store_allowed(key):
            return
        if read_only:
            number = self.engine.request_store(key, read_only=True)
        elif rainbow:
            number = self.engine.request_store(key, rainbow=True)
        else:
            number = self.engine.request_store(key)
        self._wait_for(key, number, label, keyboard, read_only)

    def _is_black(self, key):
        """The colour a store on `key` would write, after brightness, is black."""
        return eng.effective_colours(self.cfg, [key])[key] == (0, 0, 0)

    def _wait_for(self, key, number, label, keyboard, read_only=False):
        """Grey `key`'s Store until request `number` has its outcome or is given up."""
        wait = {"sent": self._now(), "label": label, "noticed": False}
        if keyboard:
            wait["keyboard"] = True
            wait["read"] = read_only    # names a Read that is refused before the engine says what it was
        self._storing.setdefault(key, {})[number] = wait
        self._refresh()

    def _end_wait(self, key, number):
        """Stop waiting for request `number` on `key` and return its wait; a number not waited for
        changes nothing and gives None."""
        waits = self._storing.get(key)
        if waits is None:
            return None
        wait = waits.pop(number, None)
        if wait is not None and not waits:
            del self._storing[key]
        return wait

    def _set_stored(self, key, value):
        if not isinstance(self.cfg.get("stored"), dict):
            self.cfg["stored"] = {}
        self.cfg["stored"][eng.settings_key(key)] = value

    def _record_outcome(self, o, ask=True):
        """End the wait of an outcome's request and record it in cfg["stored"]: a success stores its
        value, a failed attempt "unknown", a failure without attempt changes nothing. Returns the
        outcome's part of the notice, or None when there is none. A keyboard outcome is recorded
        by _record_keyboard_outcome; `ask` False never asks the user anything."""
        wait = self._end_wait(o["key"], o["id"])
        # a refusal made before the engine knew the request was for the keyboard has no verdict
        if (o.get("verdict") is not None or (wait is not None and wait.get("keyboard"))
                or self._store_kind(o["key"]) == _KEYBOARD):
            return self._record_keyboard_outcome(o, wait, ask)
        if o["ok"]:
            value = o["stored"]
            message = (f"Stored the rainbow effect on {o['label']}" if value == "rainbow"
                       else f"Stored {_hex(value)} on {o['label']}")
        else:
            value = "unknown" if o["attempted"] else None
            message = f"Could not store on {o['label']}: {o['error']}"
        if o["restore_failed"]:
            message += " (could not return to the app's colour)"
        if value is not None:
            self._set_stored(o["key"], value)
        return message

    def _record_keyboard_outcome(self, o, wait, ask):
        """Record a keyboard outcome: the note is what the engine measured (`found`); a write
        starts the keep-connected time; "needs confirmation" asks the user, after this poll.
        Returns the outcome's part of the notice, or None."""
        key, verdict = o["key"], o.get("verdict")
        if verdict is None:
            # the engine's label is the key itself when the device was not found
            row = self._rows.get(key)
            label = wait["label"] if wait is not None else row["label"] if row is not None else o["label"]
        else:
            label = o["label"]
        written = o.get("written") is True
        found = o.get("found")
        if found is not None:
            self._set_stored(key, found)
        elif written:
            self._set_stored(key, "unknown")  # never left showing what was there before a write
        wait_s = o.get("wait_s")
        if isinstance(wait_s, (int, float)) and not isinstance(wait_s, bool) and wait_s > 0:
            # one source for the time: the note shows the seconds the Store button is greyed for
            self._keep_connected[key] = (self._now() + wait_s, wait_s)
        sha = o.get("other_sha256")
        if verdict == NEEDS_CONFIRMATION and not written and _is_sha256(sha) and o.get("action") in ("store", "factory"):
            if ask:
                rainbow = o["action"] == "factory"
                reason = o.get("error")
                reason = reason if isinstance(reason, str) and reason and reason != NEEDS_CONFIRMATION else None
                self.root.after(0, lambda: self._confirm_replace(key, label, rainbow, sha, reason))
            return None
        message = self._keyboard_message(o, label, written, wait)
        if o["restore_failed"]:
            message += " (could not return to the app's colour)"
        return message

    def _keyboard_message(self, o, label, written, wait=None):
        """The status-bar text for a keyboard outcome: what was measured, never more favourable.
        `wait` is the request's wait, if any: it tells a Read refused before the engine named it."""
        verdict, found = o.get("verdict"), o.get("found")
        action = o.get("action")
        if action is None and wait is not None and wait.get("read") is True:
            action = "read"
        effect = _effect_text(found)
        if verdict == STORED:
            message = (f"Stored the factory effect on {label}" if found == "factory"
                       else f"Stored {effect} on {label}")
        elif verdict == UNCONFIRMED:
            message = (f"{label} now holds {effect}, but did not report the store as done. "
                       "Use Read what is stored to check")
        elif verdict == ALREADY:
            message = f"{label} already holds {effect}; nothing written"
        elif verdict == READ:
            message = f"{label} holds {effect}"
        elif verdict == REJECTED:
            message = f"{label} refused the store; nothing changed"
        elif verdict == NOT_TAKEN:
            message = f"{label} did not take the store; nothing changed"
        elif verdict == CHANGED:
            message = f"{label} now holds something other than what was sent. {SEE_README}"
        elif verdict == NOT_VERIFIED:
            message = f"Could not check what {label} holds now. {SEE_README}"
        else:
            # a refusal, "needs confirmation" that cannot be asked, or a verdict this window does not know
            reason = o.get("error") or verdict or "no reason given"
            message = (f"Could not read what is stored on {label}: {reason}" if action == "read"
                       else f"Could not store on {label}: {reason}")
            if not written and (verdict in (None, REFUSED, NEEDS_CONFIRMATION)) \
                    and NOTHING_WRITTEN.lower() not in reason.lower():
                message += f". {NOTHING_WRITTEN}"
        wait_s = o.get("wait_s")
        if written and isinstance(wait_s, (int, float)) and not isinstance(wait_s, bool) and wait_s > 0:
            message += f" · wait {wait_s:g} seconds before unplugging it or switching it off"
        return message

    def _confirm_replace(self, key, label, rainbow, sha, reason):
        """Ask before an effect stored by other software is replaced; Yes sends the request again
        with the fingerprint of the content the engine reported, No sends nothing."""
        if self._quitting:
            return
        folder = self.engine.copy_folder or eng._data_folder()
        target = "the factory effect" if rainbow else "the colour the row shows"
        text = (f"The keyboard holds an effect this app did not store (fingerprint {sha[:8].lower()}). "
                f"Replace it with {target}? The app cannot put it back. A copy is saved in {folder} first.")
        if reason is not None:
            text = f"{reason[:1].upper()}{reason[1:]}.\n\n{text}"
        answer = messagebox.askyesno(names.APP_NAME, text)
        if self._quitting:
            return  # quitting began while the question was open: no request, no notice
        if not answer or not self._still_keyboard(key):
            self._show_notice(NOTHING_WRITTEN)
            return
        if not rainbow and self._is_black(key):
            # the colour may have become black while the question was open: ask as a click does
            answer = messagebox.askyesno(names.APP_NAME, _black_question(label))
            if self._quitting:
                return
            if not answer or not self._still_keyboard(key):
                self._show_notice(NOTHING_WRITTEN)
                return
        number = self.engine.request_store(key, rainbow=rainbow, replace_sha256=sha)
        self._wait_for(key, number, label, True)

    def _still_keyboard(self, key):
        """After a dialog, which lets other events run: the keyboard's row may still store."""
        return self._store_allowed(key) and self._store_kind(key) == _KEYBOARD

    def _record_stores_at_quit(self):
        """After the engine has stopped: record its last outcomes, and "unknown" for every request
        still waiting without one (the device may have been written). Saves only on a change; no
        notice."""
        stored = self.cfg.get("stored")
        before = dict(stored) if isinstance(stored, dict) else stored
        for o in self.engine.take_outcomes():
            self._record_outcome(o, ask=False)
        for key in list(self._storing):
            self._set_stored(key, "unknown")
        self._storing.clear()
        if self.cfg.get("stored") != before:
            self._save_now()

    def _update_stores(self):
        """Handle finished stores and stores waited on too long: record them in the config, save it
        at once and show one notice for all of them."""
        messages = []
        save = False
        for o in self.engine.take_outcomes():
            save = True
            message = self._record_outcome(o)
            if message is not None:
                messages.append(message)
        now = self._now()
        for key, waits in list(self._storing.items()):
            for number, wait in list(waits.items()):
                waited = now - wait["sent"]
                keyboard = wait.get("keyboard", False)
                if waited >= (KEYBOARD_STORE_GIVE_UP_SECONDS if keyboard else STORE_GIVE_UP_SECONDS):
                    self._end_wait(key, number)
                    self._set_stored(key, "unknown")
                    save = True
                    messages.append(f"No result from {wait['label']}; what it holds is unknown")
                elif waited >= STORE_WAITING_NOTICE_SECONDS and not wait["noticed"]:
                    wait["noticed"] = True
                    messages.append(f"Still waiting for an answer from {wait['label']}…" if keyboard
                                    else f"Still storing on {wait['label']}…")
        # a keep-connected time that has passed: its note goes and Store comes back
        ended = [key for key, (until, _) in self._keep_connected.items() if now >= until]
        for key in ended:
            del self._keep_connected[key]
        if save and not self._save_now():
            messages.append("Could not save config.json")
        if messages:
            self._show_notice(" · ".join(messages))
        if messages or save or ended:
            self._refresh()

    # ---------------------------------------------------------------- status
    def _status_from_engine(self, status):
        self._status = status  # called from the engine thread; read by _poll_status

    def _poll_status(self):
        """Once a second: store outcomes and waits, then the status line; always schedules the next poll."""
        try:
            self._update_stores()
            self._show_status()
        except Exception:
            log.exception("status poll failed")
        finally:
            self.root.after(1000, self._poll_status)

    def _show_status(self):
        s = self._status
        text = None
        if s:
            devs = s.get("devices", [])
            if len(devs) != len(self._rows) or any(k not in self._rows for k, *_ in devs):
                self._refresh(rebuild_rows=True)
            ka = s.get("keepalive", "idle")
            text = f"{len(devs)} devices · {s.get('state', '')} · keep-alive {ka}"
            if s.get("error"):
                text += f" · ⚠ {s['error']}"
        if self._notice is not None:
            if self._now() - self._notice[1] < NOTICE_SECONDS:
                text = self._notice[0]
            else:
                self._notice = None
                text = text or ""
        if text is not None:
            self._status_lbl.configure(text=text)

    def show(self):
        def _show():
            self.root.deiconify()
            self.root.lift()
            self.root.focus_force()
            self.root.update_idletasks()
            winutil.dark_title_bar(int(self.root.wm_frame(), 16), self.theme is DARK)
        self.root.after(0, _show)

    def hide(self):
        self.root.withdraw()

    # ---------------------------------------------------------------- tray
    def _icon_image(self, size=64):
        return make_icon(hidutil.parse_color(self.cfg["color"]), size, dimmed=self.cfg["mode"] != "colour")

    def _update_window_icon(self):
        # title bar + taskbar; keep references or Tk drops the images
        self._win_icons = [ImageTk.PhotoImage(self._icon_image(s)) for s in (64, 32, 16)]
        self.root.iconphoto(True, *self._win_icons)

    def _menu(self):
        # pystray's Windows backend can't draw per-item icons, so presets show their hex instead of a colour dot
        ui = lambda f: (lambda icon, item: self.root.after(0, f))  # run on the tk thread
        # usability is decided here on the Tk thread; the checked lambdas run on the tray thread and
        # read plain Python state only, never Tk (a Tk call there can wait forever once Tk has gone)
        preset_items = []
        for name, value in self.cfg["presets"].items():
            usable = presets.is_usable(value)
            preset_items.append(pystray.MenuItem(
                f"{_menu_text(name)}  ({presets.label(value)})", ui(lambda n=name: self.load_preset(n)),
                checked=lambda item, n=name, u=usable: u and self.cfg["mode"] == "colour" and self.cfg.get("active_preset") == n,
                radio=True, enabled=usable))
        quick = pystray.Menu(*[
            pystray.MenuItem(f"{_menu_text(name)}  (#{col})", ui(lambda c=col: self.set_all_colour(c)))
            for name, col in eng.QUICK_COLOURS.items()
        ])
        return pystray.Menu(
            *preset_items,
            pystray.MenuItem("Quick colours", quick),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem("Open…", ui(self.show), default=True),
            pystray.MenuItem("Off", ui(lambda: self.set_mode("colour" if self.cfg["mode"] == "off" else "off")),
                             checked=lambda item: self.cfg["mode"] == "off"),
            pystray.MenuItem("Onboard effects", ui(lambda: self.set_mode("colour" if self.cfg["mode"] == "onboard" else "onboard")),
                             checked=lambda item: self.cfg["mode"] == "onboard"),
            pystray.MenuItem("Start with Windows", ui(lambda: self.toggle_autostart()),
                             checked=lambda item: self._autostart_on),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem("Quit", ui(self.quit)),
        )

    def _start_tray(self):
        self.icon = pystray.Icon(names.APP_NAME, self._icon_image(), names.APP_NAME, self._menu())
        self.icon.run_detached()

    def _update_tray(self):
        if not self.icon:
            return
        self.icon.icon = self._icon_image()
        self._update_window_icon()
        self.icon.menu = self._menu()
        state = "off" if self.cfg["mode"] == "off" else "onboard effects" if self.cfg["mode"] == "onboard" else (
            f"#{self.cfg['color']}" if self.cfg["sync"] else "per-device colours")
        self.icon.title = f"{names.APP_NAME} · {state}"
        try:
            self.icon.update_menu()
        except Exception:
            pass


def run(show=False):
    app_ref = {}

    def on_second_launch():
        if "app" in app_ref:
            app_ref["app"].show()

    kind, shown = winutil.single_instance(on_second_launch)
    if kind == winutil.SECOND and shown:
        return 0  # the running instance has been asked to show its window
    if kind != winutil.FIRST:
        # No window exists yet: the Windows message box, not Tk, which would put up an empty one.
        winutil.message_box(names.APP_NAME, winutil.refusal_text(kind))
        return 1
    eng.setup_file_logging()    # only now: a copy that was refused makes no folder and opens no log
    try:
        import ctypes
        ctypes.windll.shcore.SetProcessDpiAwareness(1)  # crisp text on scaled displays
        # own taskbar identity, so Windows shows our icon instead of grouping under pythonw.exe
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(APP_USER_MODEL_ID)
    except Exception:
        pass
    app = App()
    app_ref["app"] = app
    app.run(show=show)
    return 0
