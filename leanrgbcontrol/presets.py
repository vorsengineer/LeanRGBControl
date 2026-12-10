"""Preset values: a saved lighting setup, or (old form) a single colour string.

A preset value comes from a hand-editable JSON file, so every field may have
any JSON type. Invalid fields are skipped one by one; nothing here raises.
"""

import copy
import math
import re

_COLOUR = re.compile(r"#?[0-9A-Fa-f]{6}")


def _colour(value):
    """The colour upper-case without '#', or None if value is not a colour string."""
    if isinstance(value, str) and _COLOUR.fullmatch(value):
        return value.lstrip("#").upper()
    return None


def _brightness(value):
    """The brightness rounded and clamped to 0-100, or None if value is not a number."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    if isinstance(value, float) and not math.isfinite(value):
        return None
    return max(0, min(100, round(value)))


def _config_brightness(value):
    """A brightness read from the config, normalised; 100 if it is not a number."""
    brightness = _brightness(value)
    return 100 if brightness is None else brightness


def shown_brightness(value) -> int:
    """A config brightness as shown: a number rounded and clamped to 0-100, anything else 100."""
    return _config_brightness(value)


def _device(cfg, key):
    """The config's entry for a device; a missing or non-dict entry reads as empty."""
    entry = cfg["devices"].get(key)
    return entry if isinstance(entry, dict) else {}


def is_usable(value) -> bool:
    if isinstance(value, dict):
        return _colour(value.get("color")) is not None
    return _colour(value) is not None


def is_full(value) -> bool:
    return isinstance(value, dict) and is_usable(value)


def snapshot(cfg) -> dict:
    devices = {}
    for key in cfg["devices"]:
        dcfg = _device(cfg, key)
        colour = dcfg.get("color", cfg["color"])
        devices[key] = {
            "color": _colour(colour) or copy.deepcopy(colour),
            "brightness": _config_brightness(dcfg.get("brightness")),
        }
    return {
        "color": _colour(cfg["color"]),
        "sync": bool(cfg["sync"]),
        "brightness": _config_brightness(cfg["brightness"]),
        "devices": devices,
    }


def apply(cfg, value) -> bool:
    if not is_usable(value):
        return False
    if not isinstance(value, dict):
        cfg["color"] = _colour(value)
        cfg["sync"] = True
        cfg["mode"] = "colour"
        return True

    cfg["color"] = _colour(value["color"])
    if isinstance(value.get("sync"), bool):
        cfg["sync"] = value["sync"]
    brightness = _brightness(value.get("brightness"))
    if brightness is not None:
        cfg["brightness"] = brightness
    devices = value.get("devices")
    if isinstance(devices, dict):
        for key, entry in devices.items():
            if not isinstance(entry, dict):
                continue
            existing = _device(cfg, key)
            colour = _colour(entry.get("color"))
            brightness = _brightness(entry.get("brightness"))
            cfg["devices"][key] = {
                **existing,
                "color": colour or existing.get("color", cfg["color"]),
                "brightness": brightness if brightness is not None else existing.get("brightness", 100),
            }
    cfg["mode"] = "colour"
    return True


def matches(cfg, value) -> bool:
    if not is_usable(value):
        return False
    current = _colour(cfg["color"])
    if not isinstance(value, dict):
        return current == _colour(value) and bool(cfg["sync"])

    if current != _colour(value["color"]):
        return False
    sync = value.get("sync")
    if isinstance(sync, bool) and bool(cfg["sync"]) != sync:
        return False
    brightness = _brightness(value.get("brightness"))
    if brightness is not None and _config_brightness(cfg["brightness"]) != brightness:
        return False
    devices = value.get("devices")
    if isinstance(devices, dict):
        for key, entry in devices.items():
            if not isinstance(entry, dict):
                continue
            dcfg = _device(cfg, key)
            brightness = _brightness(entry.get("brightness"))
            if brightness is not None and _config_brightness(dcfg.get("brightness")) != brightness:
                return False
            colour = _colour(entry.get("color"))
            if sync is False and colour is not None and _colour(dcfg.get("color", cfg["color"])) != colour:
                return False
    return True


def label(value) -> str:
    if not is_usable(value):
        return "unusable"
    if isinstance(value, dict):
        if value.get("sync") is False:
            return "per-device"
        return "#" + _colour(value["color"])
    return "#" + _colour(value)
