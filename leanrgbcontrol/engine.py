"""Device engine: one worker thread owns all HID access.

The UI (or the headless `hold` command) posts the desired state; the worker applies the latest
state, keeps devices that need it alive, and re-applies after sleep or a device dropping out.
"""
import itertools
import json
import logging
import os
import queue
import threading
import time
from copy import deepcopy
from dataclasses import dataclass
from pathlib import Path

from . import discovery, hidutil, names, winutil
from .catalog import PRODUCTS, RECEIVER_IDS
from .k100_store import (ALREADY, INTENT_FACTORY, INTENT_READ, INTENT_STATIC, NOT_VERIFIED, READ, REFUSED,
                         STORED, StoreResult)

log = logging.getLogger(__name__)


def _data_folder():
    """%LOCALAPPDATA%\\LeanRGBControl, the app's folder for its settings, log and copies (not created here)."""
    return Path(os.environ.get("LOCALAPPDATA", Path.home())) / names.APP_NAME


def default_config_path():
    """The settings file in the app's folder."""
    return _data_folder() / "config.json"


CONFIG = default_config_path()
KEEPALIVE_INTERVAL = 5.0
STOP_WAIT_WHILE_STORING = 10  # seconds `stop` waits for the engine while a store is in progress
KEYBOARD_STOP_WAIT = 70       # the same while a keyboard store is in progress (its worst case is about 66 s)
KEYBOARD_WAIT_S = 30          # seconds the keyboard is to stay connected after a store that wrote
WIRELESS_RETRIES = 3          # timeout passes in a row the receiver children check may ask for a detection
SLEEP_GAP = KEEPALIVE_INTERVAL * 4   # a longer gap between two time notes is taken as the PC not running
DETECT_TRIES = 10             # detections an apply makes, 2 s apart, until one finds a light

DEFAULT_CONFIG = {
    "color": "004DFF",        # colour used for all devices while "sync" is on
    "sync": True,
    "brightness": 100,        # global, percent
    "mode": "colour",         # colour | off | onboard
    "devices": {},            # key -> {"color": "RRGGBB", "brightness": 0-100}
    "presets": {"Work blue": "004DFF", "Night red": "FF2000", "Warm white": "FFB070", "Purple": "8A2BE2"},
    "active_preset": "Work blue",
}

QUICK_COLOURS = {
    "Blue": "004DFF", "Red": "FF0000", "Green": "00FF40", "White": "FFFFFF",
    "Purple": "8A2BE2", "Orange": "FF6A00", "Cyan": "00E5FF",
}


def _read_settings():
    """The settings file's object, or None when there is no file or it cannot be read as settings
    (not UTF-8, not JSON, or not a JSON object). A byte-order mark is allowed."""
    try:
        data = json.loads(CONFIG.read_text(encoding="utf-8-sig"))
    except (FileNotFoundError, ValueError):   # ValueError covers decode and JSON errors
        return None
    return data if isinstance(data, dict) else None


def load_config():
    data = _read_settings() or {}
    cfg = deepcopy(DEFAULT_CONFIG)
    cfg.update(data)
    cfg["color"] = cfg["color"].lstrip("#").upper()
    return cfg


def save_config(cfg):
    """Write the settings file, making the app's folder first. A file that is there but cannot be
    read as settings is moved aside as config.unreadable.json, not written over. Raises only OSError."""
    CONFIG.parent.mkdir(parents=True, exist_ok=True)
    if CONFIG.exists() and _read_settings() is None:
        CONFIG.replace(CONFIG.with_name("config.unreadable.json"))
    tmp = CONFIG.with_suffix(".tmp")
    tmp.write_text(json.dumps(cfg, indent=2) + "\n", encoding="utf-8")
    tmp.replace(CONFIG)


def describe(light):
    """(stable key, display name, 'type · connection') for a light."""
    return light.key, light.label, light.subtitle


def scaled(hex_colour, *percents):
    r, g, b = hidutil.parse_color(hex_colour)
    f = 1.0
    for p in percents:
        f *= max(0, min(100, p)) / 100
    return int(r * f), int(g * f), int(b * f)


def settings_key(key):
    """The config key a device's settings live under: the wireless key shares the cable one."""
    return key.removesuffix("-wl")


def effective_colours(cfg, keys):
    """key -> (r, g, b) actually sent, given mode, sync, brightness."""
    out = {}
    for key in keys:
        if cfg["mode"] == "off":
            out[key] = (0, 0, 0)
            continue
        dcfg = cfg["devices"].get(settings_key(key), {})
        colour = cfg["color"] if cfg["sync"] else dcfg.get("color", cfg["color"])
        out[key] = scaled(colour, cfg["brightness"], dcfg.get("brightness", 100))
    return out


@dataclass(frozen=True)
class StoreRequest:
    """Ask the engine to store the current colour (or the rainbow) in the memory of lights with `key`.

    `id` is the request's number from `Engine.request_store`; its outcome carries the same number.
    For a keyboard with a stored effect, `rainbow` means its factory effect; `read_only` reads what
    it holds and writes nothing; `replace_sha256` confirms replacing the effect with that SHA-256.
    """
    key: str
    rainbow: bool = False
    id: int = 0
    read_only: bool = False
    replace_sha256: str | None = None


class Engine:
    def __init__(self, on_status=None):
        self._q = queue.Queue()
        self._outcomes = queue.Queue()   # one dict per handled StoreRequest, oldest first
        self._on_status = on_status or (lambda s: None)
        self._devs = []          # list of (key, label, sub, driver)
        self._cfg = None
        self._stop = threading.Event()
        self._applied_mode = None
        self._fp = None
        self._request_ids = itertools.count(1)  # numbers handed out by request_store
        self._store_in_progress = False  # set by the engine thread from the first store packet to the restore's end
        self._store_wait = STOP_WAIT_WHILE_STORING    # what `stop` waits while a store is in progress
        self._keyboard_line_logged = False            # the request being handled logged its `k100air store:` line
        self._copy_folder = _data_folder()            # where a keyboard store saves a copy of a replaced effect
        # settings key -> monotonic time at which a keyboard request's result came back with `written`
        # True. Kept in memory only: restarting the app within KEYBOARD_WAIT_S gets around it.
        self._keyboard_written_at = {}
        self._other_rgb = winutil.other_rgb_programs  # other RGB programs running; OSError when unreadable
        self._reapply_due = False        # a restore after a store failed: the next timeout pass re-applies
        self._receivers = {}             # receiver path -> ReceiverChildren from the last detection
        self._wireless_runs = 0          # timeout passes in a row in which the children check asked for a detection
        self._settled = None             # after giving up: receiver path -> the readable list given up on
        self._last_note = None           # (monotonic, wall) time of the last time note; None before the first
        self._slept_seen = False         # a long gap between notes was seen since the last batch began
        self._first_apply_done = False   # a settings apply has run (returned or raised) at least once
        self.status ={"devices": [], "state": "starting", "keepalive": "idle", "error": None}
        self._thread = threading.Thread(target=self._run, name="engine", daemon=True)

    # -- public API (any thread) ---------------------------------------------------------------
    def start(self, cfg):
        self._q.put(deepcopy(cfg))
        self._thread.start()

    def apply(self, cfg):
        self._q.put(deepcopy(cfg))

    def stop(self, timeout=3):
        """Stop the engine; while a store is in progress wait for it up to STOP_WAIT_WHILE_STORING,
        or KEYBOARD_STOP_WAIT while a keyboard store runs."""
        self._stop.set()
        self._q.put(None)
        if self._store_in_progress:
            timeout = max(timeout, self._store_wait)
        self._thread.join(timeout)

    def device_list(self):
        return [(k, label, sub) for k, label, sub, _ in self._devs]

    @property
    def copy_folder(self):
        """The folder a keyboard store saves a copy of a replaced effect in."""
        return self._copy_folder

    def storable(self):
        """Keys of attached lights that can store lighting in their own memory."""
        return _storable(self._devs)

    def cable_only(self):
        """Keys of attached lights that could store only when connected by cable."""
        return _cable_only(self._devs)

    def keyboard_keys(self):
        """Keys of attached lights that store through `store_effect` (the keyboard by cable)."""
        return _keyboard_keys(self._devs)

    def store_kinds(self):
        """(storable(), cable_only(), keyboard_keys()) from one look at the device list."""
        devs = list(self._devs)
        return _storable(devs), _cable_only(devs), _keyboard_keys(devs)

    def request_store(self, key, *, rainbow=False, read_only=False, replace_sha256=None):
        """Queue one store on `key`; returns the request's number, which its outcome's "id" carries."""
        request_id = next(self._request_ids)
        self._q.put(StoreRequest(key, rainbow, request_id, read_only, replace_sha256))
        return request_id

    def take_outcomes(self):
        """Every store outcome not yet taken, oldest first."""
        out = []
        while True:
            try:
                out.append(self._outcomes.get_nowait())
            except queue.Empty:
                return out

    # -- worker ---------------------------------------------------------------------------------
    def _publish(self, **kw):
        self.status.update(kw)
        try:
            self._on_status(dict(self.status))
        except Exception:
            pass

    @staticmethod
    def _fingerprint():
        """Which Corsair HID interfaces are present right now (cheap; paths change on reconnect)."""
        try:
            return frozenset((d["product_id"], d["interface_number"], d["usage_page"], d["path"])
                             for d in hidutil.hid.enumerate(hidutil.CORSAIR_VID, 0))
        except Exception:
            return None

    def _note_time(self):
        """Note the time; a long gap since the last note marks the next batch as slept.

        Called after every step of the engine thread that can block (the queue wait, a pause, a
        detection, a call to a light, a store request), so a gap measures one step, never a whole
        batch. A gap counts when the monotonic clock moved more than SLEEP_GAP, or when the wall
        clock moved more than SLEEP_GAP further than the monotonic clock (a sleep the monotonic
        clock may not count). A wall clock set back never counts.
        """
        mono, wall = time.monotonic(), time.time()
        if self._last_note is not None:
            last_mono, last_wall = self._last_note
            dm, dw = mono - last_mono, wall - last_wall
            if dm > SLEEP_GAP or dw - dm > SLEEP_GAP:
                self._slept_seen = True
                log.info("no engine activity for %d s (PC sleep or a stalled call); treating it as a wake",
                         int(max(dm, dw)))
        self._last_note = (mono, wall)

    def _pause(self, seconds):
        """Sleep `seconds`, with a time note on each side."""
        self._note_time()
        time.sleep(seconds)
        self._note_time()

    def _detect(self, cfg):
        self._fp = self._fingerprint()
        for *_, d in self._devs:
            try:
                d.close()
            except Exception:
                pass
        found = []
        try:
            result = discovery.scan(cfg)
        finally:
            self._note_time()
        for d in result.lights:
            key, label, sub = describe(d)
            found.append((key, label, sub, d))
        self._devs = found
        self._receivers = result.receivers
        log.info("detected %d device(s): %s", len(found), ", ".join(k for k, *_ in found) or "none")
        for children in result.receivers.values():
            if children.listed is None:
                listed = "unreadable"
            else:
                listed = ", ".join(str(n) for n in sorted(children.listed)) or "none"
            if children.pending:
                listed += " (pending: %s)" % ", ".join(str(n) for n in sorted(children.pending))
            log.info("receiver children: %s", listed)
        self._publish(devices=self.device_list())
        return found

    def _apply(self, cfg, redetect=False):
        if redetect or not self._devs:
            if redetect or not self._first_apply_done:
                # devices may still be arriving (logon, a USB change, a wake): try for a while
                for attempt in range(DETECT_TRIES):
                    if self._detect(cfg):
                        break
                    self._pause(2)
            else:
                # a later settings apply with no light: one look; the timeout pass picks up arrivals
                seen = self._fp
                if not self._detect(cfg):
                    # keep the last full detection's fingerprint: an arrival during this look is
                    # re-detected on the next pass
                    self._fp = seen
        if not self._devs:
            self._publish(state="no devices found", keepalive="idle", error=None)
            return
        errors = []
        if cfg["mode"] == "onboard":
            for key, label, _, d in self._devs:
                try:
                    d.release()
                except Exception as exc:
                    errors.append(f"{label}: {exc}")
                finally:
                    self._note_time()
            self._applied_mode = "onboard"
            self._publish(state="Onboard effects", keepalive="idle", error="; ".join(errors) or None)
            return
        colours = effective_colours(cfg, [k for k, *_ in self._devs])
        for key, label, _, d in self._devs:
            try:
                d.set_color(colours[key])
            except Exception as exc:
                errors.append(f"{label}: {exc}")
            finally:
                self._note_time()
        self._applied_mode = cfg["mode"]
        if cfg["mode"] == "off":
            state = "LEDs off"
        elif cfg["sync"]:
            state = f"#{cfg['color']} on all devices"
        else:
            state = "Per-device colours"
        self._publish(state=state, keepalive="running", error="; ".join(errors) or None)

    def _keepalive(self):
        failed = []
        for key, label, _, d in self._devs:
            if not getattr(d, "needs_keepalive", False):
                continue
            try:
                d.keepalive()
            except Exception as exc:
                failed.append(label)
                log.warning("%s: keepalive failed (%s)", label, exc)
            finally:
                self._note_time()
        return failed

    def _engine_error(self, exc):
        log.exception("engine error")
        self._publish(error=str(exc), keepalive="error")

    def _apply_settings(self, cfg):
        """Apply one settings snapshot; an error is reported as before and does not end the batch."""
        try:
            self._cfg = cfg
            log.info("apply: mode=%s sync=%s colour=%s", cfg["mode"], cfg["sync"], cfg["color"])
            try:
                self._apply(cfg)
            finally:
                self._first_apply_done = True
        except Exception as exc:
            self._engine_error(exc)

    def _process(self, items):
        """Handle queue items in order: runs of settings collapse to their newest, every request runs.

        False when a stop (None) was among the items; nothing after the stop is handled.
        """
        pending = None
        for item in items:
            if item is None:
                if pending is not None:
                    self._apply_settings(pending)
                return False
            if isinstance(item, StoreRequest):
                if pending is not None:
                    self._apply_settings(pending)
                    pending = None
                self._handle_request(item)
            else:
                pending = item
        if pending is not None:
            self._apply_settings(pending)
        return True

    def _handle_request(self, req):
        """Store on every attached light with the request's key and queue exactly one outcome."""
        outcome = {"id": req.id, "key": req.key, "label": req.key, "ok": False, "attempted": False, "stored": None,
                   "error": None, "restore_failed": False,
                   # filled in by a keyboard store; a hub store leaves them as they are
                   "action": None, "verdict": None, "written": None, "found": None, "other_sha256": None,
                   "copy_path": None, "wait_s": 0}
        self._keyboard_line_logged = False
        try:
            # marked before the stop flag is read: either `stop` sees a store in progress and waits
            # the longer time, or this sees the flag and stores nothing
            self._store_in_progress = True
            if self._stop.is_set():
                # `stop` may already be waiting with its short timeout: do not begin a write it
                # could cut short. A store that has begun is never interrupted.
                outcome["error"] = "the app is closing"
                return
            outcome["error"] = self._store(req, outcome)
            outcome["ok"] = outcome["error"] is None
        except Exception as exc:
            log.exception("store on %s failed unexpectedly", req.key)
            outcome["error"] = str(exc)
        finally:
            self._store_in_progress = False
            self._store_wait = STOP_WAIT_WHILE_STORING
            # a keyboard store that logged its `k100air store:` line gets no second line; every
            # other request (also one that raised before that line) gets the generic one
            if not self._keyboard_line_logged:
                if outcome["ok"]:
                    log.info("stored %s on %s", outcome["stored"], outcome["label"])
                else:
                    log.info("store on %s failed: %s", outcome["label"], outcome["error"])
            self._outcomes.put(outcome)
            self._note_time()

    def _store(self, req, outcome):
        """The store itself; fills `outcome` in and returns the failure reason, or None on success."""
        cfg = self._cfg
        if cfg is None:
            return "not ready"
        matching = [(label, d) for key, label, _, d in self._devs if key == req.key]
        if not matching:
            return "the keyboard is not connected" if _is_keyboard_key(req.key) else "device not attached"
        outcome["label"] = matching[0][0]
        if req.key in self.cable_only():
            reason = "connect the keyboard by its USB cable"
            # no keyboard store: it logs the generic line, never a `k100air store:` line
            outcome.update(action=_action(req), verdict=REFUSED, written=False)
            return reason
        lights = [(label, d) for label, d in matching if getattr(d, "can_store", False)]
        if not lights:
            return "this device cannot store lighting"
        if any(_has_store_effect(d) for _, d in lights):
            return self._store_keyboard(req, outcome, lights)
        if req.read_only or req.replace_sha256 is not None:
            # "read only" writes nothing, and a hub has nothing to read or replace: never a hub store
            return "this device has nothing to read or replace"
        onboard = cfg["mode"] == "onboard"
        if onboard and not req.rainbow:
            return "not available in Onboard effects mode"
        colour = None if onboard else effective_colours(cfg, [req.key])[req.key]
        error = None
        try:
            for _, d in lights:
                outcome["attempted"] = True
                if req.rainbow:
                    d.store_rainbow()
                else:
                    d.store(colour)
        except Exception as exc:
            error = str(exc)
        finally:
            # put the light back to what the app shows; only these lights are touched
            for label, d in lights:
                try:
                    if onboard:
                        d.release()
                    else:
                        d.set_color(colour)
                except Exception as exc:
                    log.warning("%s: could not restore lighting after store (%s)", label, exc)
                    # the light may be left showing the stored effect: settings are re-applied on the
                    # next timeout pass (an apply of settings; the store itself is never repeated)
                    outcome["restore_failed"] = True
                    self._reapply_due = True
        if error is None:
            outcome["stored"] = "rainbow" if req.rainbow else "%02X%02X%02X" % colour
        return error

    def _store_keyboard(self, req, outcome, lights):
        """A store on the keyboard with a stored effect: the checks, the store, the put-back.

        Fills `outcome` in and returns the failure reason, or None on success. A refusal here
        touches no light. The put-back follows every store that sent its first packet.
        """
        cfg = self._cfg
        action = _action(req)
        outcome.update(action=action, verdict=REFUSED, written=False)
        reason = self._keyboard_refusal(req, cfg, lights)
        if reason is not None:
            self._log_keyboard_store(action, REFUSED, False, None, reason, None)
            return reason
        label, light = lights[0]
        onboard = cfg["mode"] == "onboard"
        colour = None if onboard else effective_colours(cfg, [req.key])[req.key]
        intent = INTENT_READ if req.read_only else INTENT_FACTORY if req.rainbow else INTENT_STATIC
        # from here `stop` waits for the whole store, whose worst case is far above a hub's
        self._store_wait = KEYBOARD_STOP_WAIT
        try:
            result = light.store_effect(intent, rgb=colour if intent == INTENT_STATIC else None,
                                        replace_sha256=req.replace_sha256, copy_folder=self._copy_folder,
                                        should_stop=self._stop.is_set, note=self._note_time)
        except Exception as exc:
            # it must not raise; if it does, the write may have gone out: counted as written
            log.error("%s: store raised %s", label, type(exc).__name__)
            result = StoreResult(intent, NOT_VERIFIED, written=True, found="unknown", reason="internal error",
                                 first_sent=True)
        if result.written:
            # the next write on this keyboard waits KEYBOARD_WAIT_S from here (see _keyboard_refusal)
            self._keyboard_written_at[settings_key(req.key)] = time.monotonic()
        ok = result.verdict in (STORED, ALREADY, READ)
        outcome.update(verdict=result.verdict, written=result.written, found=result.found,
                       other_sha256=result.other_sha256, copy_path=result.copy_path,
                       wait_s=KEYBOARD_WAIT_S if result.written else 0)
        outcome["attempted"] = result.written
        outcome["stored"] = result.found if ok else None
        if result.first_sent:
            self._put_back_keyboard(label, light, colour, outcome)
        self._log_keyboard_store(action, result.verdict, result.written, result.write_status, result.reason,
                                 result.copy_path)
        return None if ok else (result.reason or result.verdict)

    def _log_keyboard_store(self, action, verdict, written, status, reason, copy):
        """The one log line of a keyboard store; `_handle_request` then logs no generic line."""
        log.info("k100air store: action=%s verdict=%s written=%s status=%s reason=%s copy=%s",
                 action, verdict, written, status, reason, copy)
        self._keyboard_line_logged = True

    def _keyboard_refusal(self, req, cfg, lights):
        """Why a keyboard store may not begin, or None. Sends nothing to any light."""
        if cfg["mode"] == "onboard" and not req.rainbow and not req.read_only:
            return "not available in Onboard effects mode"
        if len(lights) > 1:
            return "more than one K100 RGB AIR is connected"
        if not req.read_only:
            # two writes within KEYBOARD_WAIT_S were never tried on a keyboard; the window greys
            # Store as long, and this holds also when it does not. In memory only: a restart of
            # the app within that time gets around it.
            written_at = self._keyboard_written_at.get(settings_key(req.key))
            if written_at is not None and time.monotonic() - written_at < KEYBOARD_WAIT_S:
                return f"wait {KEYBOARD_WAIT_S} seconds after a store before storing again"
        try:
            names = self._other_rgb()
        except Exception:
            return "could not check for other RGB software"
        if names:
            return f"close other RGB software first (found: {', '.join(names)})"
        return None

    def _put_back_keyboard(self, label, light, colour, outcome):
        """Hand the keyboard back (every handle closed), then give it `colour`; `colour` None
        (Onboard mode) stops after the hand-back. Each step is tried; a failure is left to the next
        timeout pass."""
        steps = [("release", ())] if colour is None else [("release", ()), ("set_color", (colour,))]
        for name, args in steps:
            try:
                getattr(light, name)(*args)
            except Exception as exc:
                log.warning("%s: could not restore lighting after store (%s)", label, exc)
                # settings are re-applied on the next timeout pass; the store is never repeated
                outcome["restore_failed"] = True
                self._reapply_due = True
            finally:
                self._note_time()

    def _run_batch(self, items, slept):
        """One pass of the loop for the items read from the queue (empty after a timeout).

        False when a stop was among the items.
        """
        if not items:
            if self._cfg:
                # Devices come and go (display standby, USB suspend, re-plug): if the set of
                # Corsair interfaces changed, re-detect so no device is lost for good.
                fp = self._fingerprint()
                changed = fp is not None and fp != self._fp
                # a wireless device can come and go behind a receiver without any USB change
                wireless = self._children_changed(fp)
                # after a failed restore, or when a receiver's children changed, the settings are
                # re-applied in place of the keep-alives
                restore_failed, self._reapply_due = self._reapply_due, False
                keep_alive = self._applied_mode in ("colour", "off") and not restore_failed and not wireless
                failed = self._keepalive() if keep_alive else []
                if slept or failed or changed or wireless or restore_failed:
                    log.info("re-applying (slept=%s, keepalive failed=%s, devices changed=%s, wireless changed=%s, "
                             "restore failed=%s)", slept, failed, changed, wireless, restore_failed)
                    self._reapply_after_settling()
                elif self._applied_mode in ("colour", "off") and self._devs:
                    self._publish(keepalive="running")
            return True
        if slept and self._cfg and not any(isinstance(i, dict) for i in items):
            # woke up and no new settings arrived: re-apply before handling the requests
            log.info("re-applying (slept=True) before handling requests")
            try:
                self._reapply_after_settling()
            except Exception as exc:
                self._engine_error(exc)
        return self._process(items)

    def _children_changed(self, fp):
        """True when a receiver now lists other children than the last detection accounted for.

        Reads nothing when the fingerprint holds no receiver. An unreadable list is never a change.
        At most WIRELESS_RETRIES passes in a row ask for a detection; then the check gives up until
        the lists change. Modifies `_wireless_runs` and `_settled` only, never `_receivers`.
        """
        if fp is None or not any(entry[0] in RECEIVER_IDS for entry in fp):
            return False
        try:
            now = discovery.receiver_children()
        except Exception:
            log.debug("reading the receivers' children failed", exc_info=True)
            return False
        known = {path: listed for path, listed in now.items() if listed is not None}
        if not known:
            return False
        # a pending child is not accounted for; a path without a record has nothing accounted for
        empty = frozenset()
        differs = any(listed != (self._receivers[path].accounted if path in self._receivers else empty)
                      for path, listed in known.items())
        if not differs:
            self._wireless_runs, self._settled = 0, None
            return False
        if self._settled is not None:
            if all(path in self._settled and self._settled[path] == listed for path, listed in known.items()):
                return False      # still what was given up on
            self._settled, self._wireless_runs = None, 0
        self._wireless_runs += 1
        if self._wireless_runs > WIRELESS_RETRIES:
            self._settled = dict(known)
            log.info("receiver children still differ after %d detections; waiting for the list to change",
                     WIRELESS_RETRIES)
            return False
        return True

    def _reapply_after_settling(self):
        """Re-detect and apply the current settings, after letting USB settle."""
        self._pause(2)
        self._apply(self._cfg, redetect=True)

    def _run(self):
        while not self._stop.is_set():
            items = []
            self._note_time()
            try:
                items.append(self._q.get(timeout=KEEPALIVE_INTERVAL))
            except queue.Empty:
                pass
            # take everything else waiting; _process collapses settings and keeps requests in order
            while True:
                try:
                    items.append(self._q.get_nowait())
                except queue.Empty:
                    break
            if self._stop.is_set():
                break
            self._note_time()
            # a long gap seen anywhere since the last batch began (in it, or in this wait) is used once
            slept, self._slept_seen = self._slept_seen, False
            try:
                if not self._run_batch(items, slept):
                    break
            except Exception as exc:
                self._engine_error(exc)
        for *_, d in self._devs:
            try:
                d.close()
            except Exception:
                pass


def _action(req):
    """What a keyboard request asks for: "read", "factory" or "store"."""
    return "read" if req.read_only else "factory" if req.rainbow else "store"


def _has_store_effect(light):
    return callable(getattr(light, "store_effect", None))


def _storable(devs):
    return {k for k, _, _, d in devs if getattr(d, "can_store", False)}


def _cable_only(devs):
    return {k for k, _, _, d in devs if getattr(d, "store_needs_cable", False)}


def _keyboard_keys(devs):
    return {k for k, _, _, d in devs if getattr(d, "can_store", False) and _has_store_effect(d)}


def _is_keyboard_key(key):
    """True when `key` belongs to a catalogue product whose stored effect can be written (cable or
    wireless entry); decided from the key alone, nothing is touched."""
    return any(p.stored_effect and p.key == settings_key(key) for p in PRODUCTS)


def log_path():
    """Where the log file is, or would be (nothing is created here)."""
    return _data_folder() / f"{names.APP_NAME}.log"


_log_file = None      # the log file this process writes, once setup_file_logging has added it


def active_log_file():
    """The log file this process is writing, or None when it has set none up (yet)."""
    return _log_file


def setup_file_logging():
    """Rotating log in %LOCALAPPDATA%\\LeanRGBControl\\LeanRGBControl.log (2 x 1 MB).

    Returns the log file's path, or None (and no handler added) when the folder or the file
    cannot be made: the app then runs without a log file."""
    from logging.handlers import RotatingFileHandler
    path = log_path()
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        handler = RotatingFileHandler(path, maxBytes=1_000_000, backupCount=1, encoding="utf-8")
    except OSError:
        return None
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
    global _log_file
    root = logging.getLogger()
    root.addHandler(handler)
    root.setLevel(logging.INFO)
    _log_file = path
    return path
