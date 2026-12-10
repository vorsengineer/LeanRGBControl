"""The engine drives the lights that discovery finds; colours follow mode, sync and brightness."""
import logging
from copy import deepcopy

import pytest

from leanrgbcontrol import catalog, discovery, engine, hidutil, link, winutil
from leanrgbcontrol import k100_store as ks
from leanrgbcontrol import lights as lights_module


class StubLight:
    needs_keepalive = True

    def __init__(self, key, label="Light", subtitle="Device", name=None):
        self.key = key
        self.label = label
        self.subtitle = subtitle
        self.name = name or label
        self.calls = []

    def set_color(self, *args, **kwargs):
        self.calls.append(("set_color", args, kwargs))

    def keepalive(self):
        self.calls.append(("keepalive",))

    def release(self):
        self.calls.append(("release",))

    def close(self):
        self.calls.append(("close",))


def _cfg(**changes):
    cfg = deepcopy(engine.DEFAULT_CONFIG)
    cfg.update(changes)
    return cfg


def _no_sleep(monkeypatch):
    def fail(seconds):
        raise AssertionError(f"slept {seconds}s in a test")
    monkeypatch.setattr(engine.time, "sleep", fail)


def test_describe_reads_light_attributes():
    light = StubLight("k100air-wl", "K100 RGB AIR", "Keyboard · Wireless", name="K100 RGB AIR (wireless)")
    assert engine.describe(light) == ("k100air-wl", "K100 RGB AIR", "Keyboard · Wireless")


def test_effective_colours_modes():
    devices = {"a": {"color": "FF0000"}}
    keys = ["a", "b"]
    assert engine.effective_colours(_cfg(mode="off", devices=devices), keys) == {"a": (0, 0, 0), "b": (0, 0, 0)}
    assert engine.effective_colours(_cfg(color="00FF00", sync=True, devices=devices), keys) == {
        "a": (0, 255, 0), "b": (0, 255, 0)}
    assert engine.effective_colours(_cfg(color="00FF00", sync=False, devices=devices), keys) == {
        "a": (255, 0, 0), "b": (0, 255, 0)}


def test_effective_colours_brightness():
    cfg = _cfg(color="FF2000", brightness=50, devices={"a": {"brightness": 100}})
    assert engine.effective_colours(cfg, ["a"]) == {"a": (127, 16, 0)}


def test_apply_passes_config_to_discovery_and_sets_colours(monkeypatch):
    _no_sleep(monkeypatch)
    lights = [StubLight("lnp"), StubLight("mm800")]
    seen = []
    monkeypatch.setattr(discovery, "scan", lambda settings: seen.append(settings) or discovery.Scan(lights, {}))
    cfg = _cfg(color="004DFF", sync=True, brightness=100)

    engine.Engine()._apply(cfg)

    assert seen == [cfg]
    for light in lights:
        assert light.calls == [("set_color", ((0, 77, 255),), {})]


def test_apply_onboard_releases(monkeypatch):
    _no_sleep(monkeypatch)
    lights = [StubLight("lnp"), StubLight("mm800")]
    monkeypatch.setattr(discovery, "scan", lambda settings: discovery.Scan(lights, {}))
    eng = engine.Engine()

    eng._apply(_cfg(mode="onboard"))

    for light in lights:
        assert light.calls == [("release",)]
    assert eng.status["state"] == "Onboard effects"


def test_engine_module_has_no_old_imports():
    assert "devices" not in vars(engine)
    assert not hasattr(engine, "_TYPES")


def test_settings_key():
    assert engine.settings_key("k100air-wl") == "k100air"
    assert engine.settings_key("ironclaw-wl") == "ironclaw"
    assert engine.settings_key("lnp") == "lnp"
    assert engine.settings_key("") == ""
    assert engine.settings_key("-wl") == ""
    assert engine.settings_key("x-wl-y") == "x-wl-y"


def test_effective_colours_wireless_uses_the_cable_entry():
    cfg = _cfg(sync=False, color="FFFFFF", brightness=100, devices={
        "k100air": {"color": "FF0000", "brightness": 50},
        "k100air-wl": {"color": "00FF00", "brightness": 100},
    })
    assert engine.effective_colours(cfg, ["k100air-wl"]) == {"k100air-wl": (127, 0, 0)}


def test_effective_colours_applies_device_brightness_with_locked_colours():
    cfg = _cfg(sync=True, color="FF2000", brightness=100, devices={"lt100": {"color": "004DFF", "brightness": 50}})
    assert engine.effective_colours(cfg, ["lt100"]) == {"lt100": (127, 16, 0)}


def test_the_settings_are_not_copied_aside_and_the_worker_has_a_plain_name():
    assert not hasattr(engine, "backup_config_once")
    assert engine.Engine()._thread.name == "engine"


# -- store requests ---------------------------------------------------------------------------

class StoreLight:
    """A light that records calls as (name, args); `fail` maps a call name to the exception it raises."""

    def __init__(self, key, label=None, can_store=True, calls=None):
        self.key = key
        self.label = label or key.upper()
        self.subtitle = "Device"
        self.can_store = can_store
        self.calls = [] if calls is None else calls
        self.fail = {}

    def _call(self, name, *args):
        self.calls.append((name, args))
        if name in self.fail:
            raise self.fail[name]

    def set_color(self, rgb):
        self._call("set_color", rgb)

    def store(self, rgb):
        self._call("store", rgb)

    def store_rainbow(self):
        self._call("store_rainbow")

    def release(self):
        self._call("release")


def _engine_with(*lights, cfg=None):
    eng = engine.Engine()
    eng._devs = [(light.key, light.label, light.subtitle, light) for light in lights]
    eng._cfg = cfg
    return eng


def _no_detection(monkeypatch, eng):
    def fail(*args, **kwargs):
        raise AssertionError("a request must not detect, apply or keep alive")
    monkeypatch.setattr(eng, "_detect", fail)
    monkeypatch.setattr(eng, "_apply", fail)
    monkeypatch.setattr(eng, "_keepalive", fail)


def _outcome(key, label, ok, attempted, stored, error, *, id=0, restore_failed=False):
    return {"id": id, "key": key, "label": label, "ok": ok, "attempted": attempted, "stored": stored,
            "error": error, "restore_failed": restore_failed, **HUB_FIELDS}


# the keyboard's outcome fields, as every hub outcome carries them
HUB_FIELDS = {"action": None, "verdict": None, "written": None, "found": None, "other_sha256": None,
              "copy_path": None, "wait_s": 0}


def test_requests_keep_their_place_between_settings(monkeypatch):
    _no_sleep(monkeypatch)
    hub, kb = StoreLight("lnp", "Lighting Node PRO"), StoreLight("kb", can_store=False)
    eng = _engine_with(hub, kb)
    a, b, c = _cfg(color="FF0000"), _cfg(color="00FF00"), _cfg(color="0000FF")

    result = eng._process([a, engine.StoreRequest("lnp"), b, engine.StoreRequest("lnp", rainbow=True), c, None])

    assert result is False
    assert hub.calls == [
        ("set_color", ((255, 0, 0),)), ("store", ((255, 0, 0),)), ("set_color", ((255, 0, 0),)),
        ("set_color", ((0, 255, 0),)), ("store_rainbow", ()), ("set_color", ((0, 255, 0),)),
        ("set_color", ((0, 0, 255),)),
    ]
    assert kb.calls == [("set_color", ((255, 0, 0),)), ("set_color", ((0, 255, 0),)), ("set_color", ((0, 0, 255),))]
    assert eng._cfg is c
    assert eng.take_outcomes() == [
        _outcome("lnp", "Lighting Node PRO", True, True, "FF0000", None),
        _outcome("lnp", "Lighting Node PRO", True, True, "rainbow", None),
    ]
    assert eng.take_outcomes() == []


def test_a_burst_of_settings_is_collapsed(monkeypatch):
    _no_sleep(monkeypatch)
    hub, kb = StoreLight("lnp"), StoreLight("kb", can_store=False)
    eng = _engine_with(hub, kb)

    assert eng._process([_cfg(color="FF0000"), _cfg(color="00FF00"), _cfg(color="0000FF")]) is True

    assert hub.calls == [("set_color", ((0, 0, 255),))]
    assert kb.calls == [("set_color", ((0, 0, 255),))]
    assert eng.take_outcomes() == []


def test_settings_before_a_request_are_collapsed(monkeypatch):
    _no_sleep(monkeypatch)
    hub = StoreLight("lnp")
    eng = _engine_with(hub)

    eng._process([_cfg(color="FF0000"), _cfg(color="00FF00"), engine.StoreRequest("lnp")])

    green = (0, 255, 0)
    assert hub.calls == [("set_color", (green,)), ("store", (green,)), ("set_color", (green,))]
    assert [o["stored"] for o in eng.take_outcomes()] == ["00FF00"]


def test_request_stores_the_effective_colour(monkeypatch):
    _no_sleep(monkeypatch)
    hub = StoreLight("lnp")
    eng = _engine_with(hub, cfg=_cfg(color="FF2000", brightness=50, devices={"lnp": {"brightness": 50}}))
    _no_detection(monkeypatch, eng)

    eng._process([engine.StoreRequest("lnp")])

    assert hub.calls == [("store", ((63, 8, 0),)), ("set_color", ((63, 8, 0),))]
    assert eng.take_outcomes() == [_outcome("lnp", "LNP", True, True, "3F0800", None)]


def test_request_in_off_mode_stores_black(monkeypatch):
    _no_sleep(monkeypatch)
    hub = StoreLight("lnp")
    eng = _engine_with(hub, cfg=_cfg(mode="off", color="FF2000"))
    _no_detection(monkeypatch, eng)

    eng._process([engine.StoreRequest("lnp")])

    assert hub.calls == [("store", ((0, 0, 0),)), ("set_color", ((0, 0, 0),))]
    assert eng.take_outcomes()[0]["stored"] == "000000"


def test_colour_request_in_onboard_mode_fails_without_touching_the_device(monkeypatch):
    _no_sleep(monkeypatch)
    hub = StoreLight("lnp")
    eng = _engine_with(hub, cfg=_cfg(mode="onboard"))
    _no_detection(monkeypatch, eng)

    eng._process([engine.StoreRequest("lnp")])

    assert hub.calls == []
    assert eng.take_outcomes() == [
        _outcome("lnp", "LNP", False, False, None, "not available in Onboard effects mode")]


def test_rainbow_request_in_onboard_mode_releases_afterwards(monkeypatch):
    _no_sleep(monkeypatch)
    hub = StoreLight("lnp")
    eng = _engine_with(hub, cfg=_cfg(mode="onboard"))
    _no_detection(monkeypatch, eng)

    eng._process([engine.StoreRequest("lnp", rainbow=True)])

    assert hub.calls == [("store_rainbow", ()), ("release", ())]
    assert eng.take_outcomes() == [_outcome("lnp", "LNP", True, True, "rainbow", None)]


def test_request_for_a_missing_key_fails_at_once(monkeypatch):
    _no_sleep(monkeypatch)
    hub = StoreLight("lnp")
    eng = _engine_with(hub, cfg=_cfg())
    _no_detection(monkeypatch, eng)

    eng._process([engine.StoreRequest("lt100")])

    assert hub.calls == []
    assert eng.take_outcomes() == [_outcome("lt100", "lt100", False, False, None, "device not attached")]


def test_request_for_a_missing_key_with_nothing_attached_fails_at_once(monkeypatch):
    _no_sleep(monkeypatch)
    eng = _engine_with(cfg=_cfg())
    _no_detection(monkeypatch, eng)

    eng._process([engine.StoreRequest("lnp")])

    assert eng.take_outcomes() == [_outcome("lnp", "lnp", False, False, None, "device not attached")]


def test_request_before_any_settings_fails(monkeypatch):
    _no_sleep(monkeypatch)
    hub = StoreLight("lnp")
    eng = _engine_with(hub, cfg=None)
    _no_detection(monkeypatch, eng)

    eng._process([engine.StoreRequest("lnp")])

    assert hub.calls == []
    assert eng.take_outcomes() == [_outcome("lnp", "lnp", False, False, None, "not ready")]


def test_request_for_a_light_that_cannot_store_fails(monkeypatch):
    _no_sleep(monkeypatch)
    kb = StoreLight("kb", "K100", can_store=False)
    eng = _engine_with(kb, cfg=_cfg())
    _no_detection(monkeypatch, eng)

    eng._process([engine.StoreRequest("kb")])

    assert kb.calls == []
    assert eng.take_outcomes() == [
        _outcome("kb", "K100", False, False, None, "this device cannot store lighting")]


def test_a_store_that_raises_still_reapplies_and_reports(monkeypatch):
    _no_sleep(monkeypatch)
    hub = StoreLight("lnp")
    hub.fail["store"] = RuntimeError("boom")
    eng = _engine_with(hub, cfg=_cfg(color="FF0000"))
    _no_detection(monkeypatch, eng)

    eng._process([engine.StoreRequest("lnp")])

    assert hub.calls == [("store", ((255, 0, 0),)), ("set_color", ((255, 0, 0),))]
    assert eng.take_outcomes() == [_outcome("lnp", "LNP", False, True, None, "boom")]


def test_a_failing_reapply_keeps_ok_and_stored_and_sets_restore_failed(monkeypatch, caplog):
    _no_sleep(monkeypatch)
    hub = StoreLight("lnp")
    hub.fail["set_color"] = OSError("unplugged")
    eng = _engine_with(hub, cfg=_cfg(color="FF0000"))
    _no_detection(monkeypatch, eng)

    with caplog.at_level(logging.INFO, logger=engine.log.name):
        eng._process([engine.StoreRequest("lnp")])

    assert hub.calls == [("store", ((255, 0, 0),)), ("set_color", ((255, 0, 0),))]
    assert eng.take_outcomes() == [_outcome("lnp", "LNP", True, True, "FF0000", None, restore_failed=True)]
    warnings = [r for r in caplog.records if r.levelno == logging.WARNING]
    assert len(warnings) == 1 and "unplugged" in warnings[0].getMessage()


def test_two_lights_with_the_same_key_are_both_stored(monkeypatch):
    _no_sleep(monkeypatch)
    first, second = StoreLight("lnp"), StoreLight("lnp")
    eng = _engine_with(first, second, cfg=_cfg(color="FF0000"))
    _no_detection(monkeypatch, eng)

    eng._process([engine.StoreRequest("lnp", rainbow=True)])

    for light in (first, second):
        assert light.calls == [("store_rainbow", ()), ("set_color", ((255, 0, 0),))]
    assert eng.take_outcomes() == [_outcome("lnp", "LNP", True, True, "rainbow", None)]


def test_request_does_not_touch_other_lights_or_status(monkeypatch):
    _no_sleep(monkeypatch)
    hub, kb = StoreLight("lnp"), StoreLight("kb", can_store=False)
    published = []
    eng = _engine_with(hub, kb, cfg=_cfg())
    eng._on_status = published.append
    eng._applied_mode = "colour"
    eng.status["state"] = "#004DFF on all devices"
    before = dict(eng.status)
    _no_detection(monkeypatch, eng)

    eng._process([engine.StoreRequest("lnp")])

    assert kb.calls == []
    assert eng.status == before
    assert published == []
    assert eng._applied_mode == "colour"
    assert len(eng.take_outcomes()) == 1


def test_storable():
    eng = _engine_with(StoreLight("lnp"), StoreLight("kb", can_store=False))
    assert eng.storable() == {"lnp"}
    assert eng.device_list() == [("lnp", "LNP", "Device"), ("kb", "KB", "Device")]
    assert _engine_with().storable() == set()


def test_request_store_and_take_outcomes_are_queue_based():
    eng = engine.Engine()

    assert eng.request_store("lnp") == 1
    assert eng.request_store("lt100", rainbow=True) == 2

    assert eng._q.get_nowait() == engine.StoreRequest("lnp", rainbow=False, id=1)
    assert eng._q.get_nowait() == engine.StoreRequest("lt100", rainbow=True, id=2)
    assert eng.take_outcomes() == []
    eng._outcomes.put({"key": "lnp"})
    eng._outcomes.put({"key": "lt100"})
    assert eng.take_outcomes() == [{"key": "lnp"}, {"key": "lt100"}]
    assert eng.take_outcomes() == []


def test_wake_up_reapply_waits_for_usb_then_runs_before_a_lone_request(monkeypatch):
    calls = []
    monkeypatch.setattr(engine.time, "sleep", lambda seconds: calls.append(("sleep", (seconds,))))
    hub = StoreLight("lnp", calls=calls)
    cfg = _cfg(color="FF0000")
    eng = _engine_with(hub, cfg=cfg)
    monkeypatch.setattr(eng, "_apply", lambda c, redetect=False: calls.append(("_apply", (c, redetect))))

    assert eng._run_batch([engine.StoreRequest("lnp")], slept=True) is True

    assert calls == [("sleep", (2,)), ("_apply", (cfg, True)), ("store", ((255, 0, 0),)),
                     ("set_color", ((255, 0, 0),))]


def test_no_wake_up_reapply_when_settings_arrive_or_not_slept(monkeypatch):
    _no_sleep(monkeypatch)
    calls = []
    hub = StoreLight("lnp", calls=calls)
    eng = _engine_with(hub, cfg=_cfg(color="FF0000"))
    monkeypatch.setattr(eng, "_apply", lambda c, redetect=False: calls.append(("_apply", (c["color"], redetect))))

    eng._run_batch([engine.StoreRequest("lnp")], slept=False)
    assert calls == [("store", ((255, 0, 0),)), ("set_color", ((255, 0, 0),))]

    calls.clear()
    eng._run_batch([_cfg(color="00FF00"), engine.StoreRequest("lnp")], slept=True)
    assert calls == [("_apply", ("00FF00", False)), ("store", ((0, 255, 0),)), ("set_color", ((0, 255, 0),))]


def test_the_outcome_carries_the_request_number(monkeypatch):
    _no_sleep(monkeypatch)
    hub = StoreLight("lnp")
    eng = _engine_with(hub, cfg=_cfg(color="FF0000"))
    _no_detection(monkeypatch, eng)
    first = eng.request_store("lnp")
    second = eng.request_store("lt100", rainbow=True)

    eng._process([eng._q.get_nowait(), eng._q.get_nowait()])

    assert first < second
    assert eng.take_outcomes() == [
        _outcome("lnp", "LNP", True, True, "FF0000", None, id=first),
        _outcome("lt100", "lt100", False, False, None, "device not attached", id=second),
    ]


def _record_timeout_pass(monkeypatch, eng):
    """What a pass after a queue timeout does, with the set of devices unchanged."""
    calls = []
    monkeypatch.setattr(engine.time, "sleep", lambda seconds: calls.append(("sleep", seconds)))
    monkeypatch.setattr(eng, "_fingerprint", lambda: eng._fp)
    monkeypatch.setattr(eng, "_keepalive", lambda: calls.append(("keepalive",)) or [])
    monkeypatch.setattr(eng, "_apply", lambda c, redetect=False: calls.append(("_apply", c, redetect)))
    return calls


@pytest.mark.parametrize("rainbow, mode, restore", [(False, "colour", "set_color"), (True, "onboard", "release")])
def test_a_failed_restore_makes_the_next_timeout_pass_reapply_the_settings(monkeypatch, rainbow, mode, restore):
    _no_sleep(monkeypatch)
    hub = StoreLight("lnp")
    hub.fail[restore] = OSError("unplugged")
    cfg = _cfg(color="FF0000", mode=mode)
    eng = _engine_with(hub, cfg=cfg)
    eng._applied_mode = mode

    eng._process([engine.StoreRequest("lnp", rainbow=rainbow)])
    [outcome] = eng.take_outcomes()
    assert (outcome["ok"], outcome["stored"], outcome["restore_failed"]) == (
        True, "rainbow" if rainbow else "FF0000", True)

    calls = _record_timeout_pass(monkeypatch, eng)
    hub.calls.clear()
    assert eng._run_batch([], slept=False) is True
    assert calls == [("sleep", 2), ("_apply", cfg, True)]
    assert hub.calls == []  # nothing is stored again

    calls.clear()
    eng._run_batch([], slept=False)
    assert calls == ([("keepalive",)] if mode == "colour" else [])


def test_without_a_failed_restore_the_timeout_pass_only_keeps_alive(monkeypatch):
    _no_sleep(monkeypatch)
    hub = StoreLight("lnp")
    hub.fail["store"] = RuntimeError("boom")
    eng = _engine_with(hub, cfg=_cfg(color="FF0000"))
    eng._applied_mode = "colour"

    eng._process([engine.StoreRequest("lnp")])
    assert eng.take_outcomes()[0]["restore_failed"] is False

    calls = _record_timeout_pass(monkeypatch, eng)
    assert eng._run_batch([], slept=False) is True
    assert calls == [("keepalive",)]
    assert eng.status["keepalive"] == "running"


class JoinRecorder:
    def __init__(self):
        self.timeouts = []

    def join(self, timeout=None):
        self.timeouts.append(timeout)


def test_stop_waits_longer_while_a_store_is_in_progress():
    eng = engine.Engine()
    eng._thread = JoinRecorder()

    eng.stop()
    eng._store_in_progress = True
    eng.stop()

    assert eng._thread.timeouts == [3, 10]


@pytest.mark.parametrize("fail", [None, "store", "set_color"])
def test_a_store_is_in_progress_from_the_first_packet_until_the_restore_ends(monkeypatch, fail):
    _no_sleep(monkeypatch)
    hub = StoreLight("lnp")
    if fail:
        hub.fail[fail] = OSError("gone")
    eng = _engine_with(hub, cfg=_cfg(color="FF0000"))
    seen = []
    record = hub._call

    def watch(name, *args):
        seen.append((name, eng._store_in_progress))
        record(name, *args)
    hub._call = watch
    assert eng._store_in_progress is False

    eng._process([engine.StoreRequest("lnp")])

    assert seen == [("store", True), ("set_color", True)]
    assert eng._store_in_progress is False
    assert len(eng.take_outcomes()) == 1


@pytest.mark.parametrize("rainbow", [False, True])
def test_a_request_handled_after_stop_stores_nothing(monkeypatch, rainbow):
    _no_sleep(monkeypatch)
    hub = StoreLight("lnp")
    eng = _engine_with(hub, cfg=_cfg(color="FF0000"))
    _no_detection(monkeypatch, eng)
    eng._stop.set()

    eng._handle_request(engine.StoreRequest("lnp", rainbow=rainbow, id=3))

    assert hub.calls == []
    assert eng.take_outcomes() == [_outcome("lnp", "lnp", False, False, None, "the app is closing", id=3)]
    assert eng._store_in_progress is False
    assert eng._reapply_due is False


class StopFlagSpy:
    """Stands in for the stop event; records whether a store was marked in progress when it was read."""

    def __init__(self, eng, set_):
        self.eng, self.set_, self.seen = eng, set_, []

    def is_set(self):
        self.seen.append(self.eng._store_in_progress)
        return self.set_


@pytest.mark.parametrize("stopping", [False, True])
def test_a_store_is_marked_in_progress_before_the_stop_flag_is_read(monkeypatch, stopping):
    _no_sleep(monkeypatch)
    hub = StoreLight("lnp")
    eng = _engine_with(hub, cfg=_cfg(color="FF0000"))
    _no_detection(monkeypatch, eng)
    eng._stop = StopFlagSpy(eng, stopping)

    eng._handle_request(engine.StoreRequest("lnp", id=2))

    assert eng._stop.seen == [True]
    assert eng._store_in_progress is False
    assert len(hub.calls) == (0 if stopping else 2)
    assert eng.take_outcomes()[0]["ok"] is not stopping


def test_a_request_without_stop_is_stored_as_before(monkeypatch):
    _no_sleep(monkeypatch)
    hub = StoreLight("lnp")
    eng = _engine_with(hub, cfg=_cfg(color="FF0000"))
    _no_detection(monkeypatch, eng)
    assert not eng._stop.is_set()

    eng._handle_request(engine.StoreRequest("lnp", id=3))

    assert hub.calls == [("store", ((255, 0, 0),)), ("set_color", ((255, 0, 0),))]
    assert eng.take_outcomes() == [_outcome("lnp", "LNP", True, True, "FF0000", None, id=3)]


def test_a_store_that_has_begun_is_not_cut_short_by_stop(monkeypatch):
    _no_sleep(monkeypatch)
    first, second = StoreLight("lnp"), StoreLight("lnp")
    eng = _engine_with(first, second, cfg=_cfg(color="FF0000"))
    _no_detection(monkeypatch, eng)
    record = first._call

    def stop_during_first_store(name, *args):
        record(name, *args)
        if name == "store":
            eng._stop.set()
    first._call = stop_during_first_store

    eng._handle_request(engine.StoreRequest("lnp", id=5))

    for light in (first, second):
        assert light.calls == [("store", ((255, 0, 0),)), ("set_color", ((255, 0, 0),))]
    assert eng.take_outcomes() == [_outcome("lnp", "LNP", True, True, "FF0000", None, id=5)]


def test_a_failing_setting_does_not_stop_the_request_after_it(monkeypatch):
    _no_sleep(monkeypatch)
    hub = StoreLight("lnp")
    eng = _engine_with(hub)
    real_apply = eng._apply
    applies = []

    def fail_first(cfg, redetect=False):
        applies.append(cfg)
        if len(applies) == 1:
            raise RuntimeError("hub gone")
        real_apply(cfg, redetect)
    monkeypatch.setattr(eng, "_apply", fail_first)

    assert eng._process([_cfg(color="FF0000"), engine.StoreRequest("lnp", id=4)]) is True

    assert eng.status["keepalive"] == "error"
    assert eng.status["error"] == "hub gone"
    assert hub.calls == [("store", ((255, 0, 0),)), ("set_color", ((255, 0, 0),))]
    assert eng.take_outcomes() == [_outcome("lnp", "LNP", True, True, "FF0000", None, id=4)]


def test_two_lights_with_the_same_key_where_the_first_store_fails(monkeypatch):
    _no_sleep(monkeypatch)
    first, second = StoreLight("lnp"), StoreLight("lnp")
    first.fail["store"] = RuntimeError("boom")
    eng = _engine_with(first, second, cfg=_cfg(color="FF0000"))
    _no_detection(monkeypatch, eng)

    eng._process([engine.StoreRequest("lnp")])

    assert first.calls == [("store", ((255, 0, 0),)), ("set_color", ((255, 0, 0),))]
    assert second.calls == [("set_color", ((255, 0, 0),))]
    assert eng.take_outcomes() == [_outcome("lnp", "LNP", False, True, None, "boom")]


def test_an_unexpected_error_in_a_request_gives_exactly_one_failed_outcome(monkeypatch):
    _no_sleep(monkeypatch)
    hub = StoreLight("lnp")
    eng = _engine_with(hub, cfg=_cfg())
    _no_detection(monkeypatch, eng)

    def broken(cfg, keys):
        raise KeyError("color")
    monkeypatch.setattr(engine, "effective_colours", broken)

    eng._process([engine.StoreRequest("lnp", id=9)])

    assert hub.calls == []
    assert eng.take_outcomes() == [_outcome("lnp", "LNP", False, False, None, "'color'", id=9)]
    assert eng.take_outcomes() == []
    assert eng._store_in_progress is False


# -- a receiver's children changing -----------------------------------------------------------

RECEIVER = b"receiver-1"
RECEIVER_ENTRY = (catalog.RECEIVER_IDS[0], 1, 0xFF42, RECEIVER)
CABLE_ENTRY = (0x1B3B, 1, 0xFF42, b"cable-1")
Children = discovery.ReceiverChildren
NONE = frozenset()


def _kids(*numbers):
    return frozenset(numbers)


class PassLight:
    """A light that records its calls, as (name, key), into a list shared with the pass's other events."""
    needs_keepalive = True

    def __init__(self, key, calls):
        self.key, self.label, self.subtitle = key, key.upper(), "Device"
        self.calls = calls

    def set_color(self, rgb):
        self.calls.append(("set_color", self.key))

    def keepalive(self):
        self.calls.append(("keepalive", self.key))

    def release(self):
        self.calls.append(("release", self.key))

    def store(self, rgb):
        self.calls.append(("store", self.key))

    def store_rainbow(self):
        self.calls.append(("store_rainbow", self.key))

    def close(self):
        pass


class Wireless:
    """An engine with a receiver in its fingerprint. `read` is what the receiver lists now; each
    detection reports `report`, or, when that is None, every listed child as accounted for."""

    def __init__(self, monkeypatch, *, remembered, read, report=None, mode="colour", fp=None):
        self.calls = []
        self.read = read
        self.report = report
        self.lights = [PassLight("kb", self.calls)]
        monkeypatch.setattr(engine.time, "sleep", lambda seconds: self.calls.append(("sleep", seconds)))
        monkeypatch.setattr(discovery, "receiver_children", self._read)
        monkeypatch.setattr(discovery, "scan", self._scan)
        eng = self.eng = engine.Engine()
        fp = frozenset({RECEIVER_ENTRY, CABLE_ENTRY}) if fp is None else fp
        monkeypatch.setattr(eng, "_fingerprint", lambda: fp)
        eng._fp = fp
        eng._cfg = _cfg(mode=mode)
        eng._applied_mode = mode
        eng._devs = [(light.key, light.label, light.subtitle, light) for light in self.lights]
        eng._receivers = remembered

    def _read(self):
        self.calls.append(("read",))
        return self.read

    def _scan(self, settings):
        self.calls.append(("scan",))
        report = self.report
        if report is None:
            report = {path: Children(listed, listed or NONE, NONE) for path, listed in self.read.items()}
        return discovery.Scan(self.lights, report)

    def run(self):
        """One timeout pass; the calls it made."""
        self.calls.clear()
        assert self.eng._run_batch([], False) is True
        return list(self.calls)


DETECTED = [("read",), ("sleep", 2), ("scan",), ("set_color", "kb")]
QUIET = [("read",), ("keepalive", "kb")]


def _reapplying(caplog):
    return [r.getMessage() for r in caplog.records if r.getMessage().startswith("re-applying")]


def test_detect_remembers_what_scan_reported(monkeypatch, caplog):
    report = {
        b"r1": Children(_kids(1, 2), _kids(1, 2), NONE),
        b"r2": Children(NONE, NONE, NONE),
        b"r3": Children(None, NONE, NONE),
        b"r4": Children(_kids(4, 1), _kids(1), _kids(4)),
    }
    light = StubLight("kb")
    monkeypatch.setattr(discovery, "scan", lambda settings: discovery.Scan([light], report))
    eng = engine.Engine()
    monkeypatch.setattr(eng, "_fingerprint", lambda: None)
    assert eng._receivers == {}

    with caplog.at_level(logging.INFO, logger=engine.log.name):
        assert eng._detect(_cfg()) == [("kb", "Light", "Device", light)]

    assert eng._receivers == report
    lines = [r.getMessage() for r in caplog.records if r.getMessage().startswith("receiver children")]
    assert lines == [
        "receiver children: 1, 2",
        "receiver children: none",
        "receiver children: unreadable",
        "receiver children: 1, 4 (pending: 4)",
    ]
    assert all(r.levelno == logging.INFO for r in caplog.records)


def test_a_child_that_appears_triggers_settle_detect_apply(monkeypatch, caplog):
    w = Wireless(monkeypatch, remembered={RECEIVER: Children(NONE, NONE, NONE)}, read={RECEIVER: _kids(1)})

    with caplog.at_level(logging.INFO, logger=engine.log.name):
        assert w.run() == DETECTED
    assert _reapplying(caplog) == [
        "re-applying (slept=False, keepalive failed=[], devices changed=False, wireless changed=True, "
        "restore failed=False)"]
    assert w.eng._receivers == {RECEIVER: Children(_kids(1), _kids(1), NONE)}

    caplog.clear()
    with caplog.at_level(logging.INFO, logger=engine.log.name):
        assert w.run() == QUIET
    assert _reapplying(caplog) == []


def test_a_child_that_leaves_triggers_a_detection(monkeypatch):
    w = Wireless(monkeypatch, remembered={RECEIVER: Children(_kids(1), _kids(1), NONE)}, read={RECEIVER: NONE})

    assert w.run() == DETECTED
    assert w.eng._receivers == {RECEIVER: Children(NONE, NONE, NONE)}
    assert w.run() == QUIET


def test_unchanged_children_only_keep_alive(monkeypatch, caplog):
    w = Wireless(monkeypatch, remembered={RECEIVER: Children(_kids(1, 2), _kids(1, 2), NONE)},
                 read={RECEIVER: _kids(1, 2)})

    with caplog.at_level(logging.INFO, logger=engine.log.name):
        assert w.run() == QUIET
    assert _reapplying(caplog) == []
    assert w.eng.status["keepalive"] == "running"


def test_an_unreadable_list_is_never_a_change(monkeypatch):
    remembered = {RECEIVER: Children(_kids(1), _kids(1), NONE)}
    w = Wireless(monkeypatch, remembered=remembered, read={RECEIVER: None})
    before = dict(remembered)

    for _ in range(5):
        assert w.run() == QUIET

    assert w.eng._receivers is remembered
    assert w.eng._receivers == before


def test_unreadable_at_detection_then_a_child_listed_is_a_change(monkeypatch):
    w = Wireless(monkeypatch, remembered={RECEIVER: Children(None, NONE, NONE)}, read={RECEIVER: _kids(1)})

    assert w.run() == DETECTED


def test_unreadable_at_detection_then_an_empty_list_is_not_a_change(monkeypatch):
    w = Wireless(monkeypatch, remembered={RECEIVER: Children(None, NONE, NONE)}, read={RECEIVER: NONE})

    assert w.run() == QUIET


GAVE_UP = "receiver children still differ after 3 detections; waiting for the list to change"


def _pending(*numbers):
    """A detection's report in which the receiver lists `numbers` and none of them answers."""
    return {RECEIVER: Children(_kids(*numbers), NONE, _kids(*numbers))}


def _gave_up(caplog):
    return [r.getMessage() for r in caplog.records if r.getMessage() == GAVE_UP]


def _sleeping_receiver(monkeypatch, read=_kids(1)):
    """The receiver listed nothing at the last detection; it lists `read` now, and every detection
    reports those children as pending."""
    return Wireless(monkeypatch, remembered={RECEIVER: Children(NONE, NONE, NONE)}, read={RECEIVER: read},
                    report=_pending(*read))


def test_a_child_pending_for_ever_gets_three_detections_then_quiet(monkeypatch, caplog):
    w = _sleeping_receiver(monkeypatch)
    assert engine.WIRELESS_RETRIES == 3

    with caplog.at_level(logging.INFO, logger=engine.log.name):
        assert [w.run() for _ in range(3)] == [DETECTED] * 3
        assert _gave_up(caplog) == []
        assert w.run() == QUIET
        assert _gave_up(caplog) == [GAVE_UP]
        logged = len(caplog.records)
        for _ in range(4):
            assert w.run() == QUIET
    assert len(caplog.records) == logged
    assert w.eng._settled == {RECEIVER: _kids(1)}


def test_a_child_that_leaves_while_pending_gets_three_fresh_detections_on_return(monkeypatch):
    w = _sleeping_receiver(monkeypatch)
    # switched off: still listed for a moment, not answering
    assert [w.run() for _ in range(2)] == [DETECTED] * 2
    # then gone from the list, which equals the accounted set: the count comes back
    w.read = {RECEIVER: NONE}
    assert w.run() == QUIET
    # back, and slow to answer
    w.read = {RECEIVER: _kids(1)}
    assert [w.run() for _ in range(3)] == [DETECTED] * 3
    assert w.run() == QUIET


def test_after_giving_up_a_changed_list_detects_again_three_times(monkeypatch):
    w = _sleeping_receiver(monkeypatch)
    assert [w.run() for _ in range(4)] == [DETECTED] * 3 + [QUIET]

    w.read, w.report = {RECEIVER: _kids(1, 2)}, _pending(1, 2)
    assert [w.run() for _ in range(4)] == [DETECTED] * 3 + [QUIET]
    assert w.eng._settled == {RECEIVER: _kids(1, 2)}


def test_after_giving_up_a_list_equal_to_the_accounted_set_resets(monkeypatch):
    w = _sleeping_receiver(monkeypatch)
    assert [w.run() for _ in range(4)] == [DETECTED] * 3 + [QUIET]
    assert w.eng._settled is not None

    w.read = {RECEIVER: NONE}
    assert w.run() == QUIET
    assert w.eng._settled is None
    assert w.eng._wireless_runs == 0

    w.read = {RECEIVER: _kids(1)}
    assert w.run() == DETECTED


@pytest.mark.parametrize("remembered", [{RECEIVER: Children(None, NONE, NONE)}, {}],
                         ids=["unreadable at detection", "no record"])
def test_a_difference_detection_does_not_resolve_is_limited(monkeypatch, remembered):
    # detection keeps finding the list unreadable (or no receiver), while each pass reads {1}
    report = dict(remembered)
    w = Wireless(monkeypatch, remembered=remembered, read={RECEIVER: _kids(1)}, report=report)

    assert [w.run() for _ in range(5)] == [DETECTED] * 3 + [QUIET] * 2


def test_a_pass_with_no_readable_list_changes_neither_count_nor_settled(monkeypatch):
    w = _sleeping_receiver(monkeypatch)
    assert w.run() == DETECTED
    w.read = {RECEIVER: None}
    assert w.run() == QUIET
    assert (w.eng._wireless_runs, w.eng._settled) == (1, None)

    w.read = {RECEIVER: _kids(1)}
    assert [w.run() for _ in range(3)] == [DETECTED] * 2 + [QUIET]
    given_up = (w.eng._wireless_runs, dict(w.eng._settled))
    w.read = {RECEIVER: None}
    assert w.run() == QUIET
    assert (w.eng._wireless_runs, w.eng._settled) == given_up
    w.read = {RECEIVER: _kids(1)}
    assert w.run() == QUIET


def test_a_pass_whose_apply_detects_several_times_counts_once(monkeypatch):
    w = _sleeping_receiver(monkeypatch)
    w.lights[:] = []    # detection finds no light: the apply's own loop detects 10 times

    assert [w.run().count(("scan",)) for _ in range(4)] == [10, 10, 10, 0]
    assert w.eng._wireless_runs == 4


def test_a_child_that_answers_at_the_second_detection(monkeypatch):
    w = _sleeping_receiver(monkeypatch)
    assert w.run() == DETECTED
    w.report = None     # the child answers now: accounted for
    assert w.run() == DETECTED
    assert w.run() == QUIET
    assert w.eng._wireless_runs == 0
    assert w.eng._settled is None


def test_a_cabled_and_paired_keyboard_causes_no_detection(monkeypatch):
    # the keyboard is on its cable and still paired: detection skipped child 1 as cabled, so no
    # light comes from the receiver, yet the child is accounted for
    w = Wireless(monkeypatch, remembered={RECEIVER: Children(_kids(1), _kids(1), NONE)}, read={RECEIVER: _kids(1)})
    assert [key for key, *_ in w.eng._devs] == ["kb"]

    for _ in range(3):
        assert w.run() == QUIET


@pytest.mark.parametrize("fp", [frozenset({CABLE_ENTRY}), frozenset(), None])
def test_no_receiver_in_the_fingerprint_means_no_read(monkeypatch, fp):
    w = Wireless(monkeypatch, remembered={}, read={RECEIVER: _kids(1)}, fp=fp)
    if fp is None:
        monkeypatch.setattr(w.eng, "_fingerprint", lambda: None)
        w.eng._fp = frozenset({CABLE_ENTRY})

    def must_not_read():
        pytest.fail("receiver_children was called")   # not an Exception: the engine cannot swallow it
    monkeypatch.setattr(discovery, "receiver_children", must_not_read)

    assert w.run() == [("keepalive", "kb")]


def test_a_receiver_gone_before_the_read_is_not_a_change(monkeypatch):
    w = Wireless(monkeypatch, remembered={RECEIVER: Children(_kids(1), _kids(1), NONE)}, read={})

    assert w.run() == QUIET
    assert w.eng._receivers == {RECEIVER: Children(_kids(1), _kids(1), NONE)}


def test_an_unknown_receiver_path_with_children_is_a_change(monkeypatch):
    w = Wireless(monkeypatch, remembered={RECEIVER: Children(NONE, NONE, NONE)},
                 read={RECEIVER: NONE, b"receiver-2": _kids(1)})

    assert w.run() == DETECTED


def test_an_unknown_receiver_path_without_children_is_not(monkeypatch):
    w = Wireless(monkeypatch, remembered={RECEIVER: Children(NONE, NONE, NONE)},
                 read={RECEIVER: NONE, b"receiver-2": NONE})

    assert w.run() == QUIET


def test_the_children_read_raising_is_logged_and_ignored(monkeypatch, caplog):
    w = Wireless(monkeypatch, remembered={}, read={})

    def broken():
        w.calls.append(("read",))
        raise OSError("receiver gone")
    monkeypatch.setattr(discovery, "receiver_children", broken)

    with caplog.at_level(logging.DEBUG, logger=engine.log.name):
        assert w.run() == QUIET
    records = [r for r in caplog.records if r.name == engine.log.name]
    assert [r.levelno for r in records] == [logging.DEBUG]
    assert records[0].exc_info is not None


def test_children_change_in_onboard_mode_detects_and_releases(monkeypatch):
    w = Wireless(monkeypatch, remembered={RECEIVER: Children(NONE, NONE, NONE)}, read={RECEIVER: _kids(1)},
                 mode="onboard")

    assert w.run() == [("read",), ("sleep", 2), ("scan",), ("release", "kb")]
    assert w.run() == [("read",)]


def test_passes_with_settings_or_requests_do_not_read_the_children(monkeypatch):
    w = Wireless(monkeypatch, remembered={}, read={RECEIVER: _kids(1)})

    w.calls.clear()
    assert w.eng._run_batch([_cfg(color="FF0000")], False) is True
    assert w.eng._run_batch([engine.StoreRequest("kb")], False) is True

    assert w.calls == [("set_color", "kb")]   # the settings applied; the request needs no device call
    assert [o["error"] for o in w.eng.take_outcomes()] == ["this device cannot store lighting"]


def test_children_change_never_stores(monkeypatch):
    calls = []
    hub, kb = StoreLight("lnp", calls=calls), StoreLight("kb", can_store=False, calls=calls)
    w = Wireless(monkeypatch, remembered={RECEIVER: Children(NONE, NONE, NONE)}, read={RECEIVER: _kids(1)})
    w.lights[:] = [hub, kb]
    w.eng._devs = [(light.key, light.label, light.subtitle, light) for light in (hub, kb)]

    for read in (_kids(1), NONE, _kids(1, 2), None, _kids(2)):
        w.read = {RECEIVER: read}
        w.run()

    assert calls and all(name == "set_color" for name, _ in calls)
    assert w.eng.take_outcomes() == []


def test_the_engine_and_the_real_discovery_agree_on_the_receiver_path(monkeypatch):
    # the real scan and receiver_children, over a fake enumeration and a fake link: the key the
    # engine remembers from detection is the key the per-pass read returns
    from tests.test_discovery import BRAGI_IF, FakeBus, FakeOpener, entry
    receiver = entry(catalog.RECEIVER_IDS[0], b"receiver", BRAGI_IF)
    opener = FakeOpener({})
    monkeypatch.setattr(hidutil.hid, "enumerate", FakeBus([receiver]))
    monkeypatch.setattr(link, "open_link", opener)
    monkeypatch.setattr(engine.time, "sleep", lambda seconds: None)
    eng = engine.Engine()
    fp = frozenset({(receiver["product_id"], 1, 0xFF42, b"receiver")})
    monkeypatch.setattr(eng, "_fingerprint", lambda: fp)
    # Onboard effects: the fake link does not act as a keyboard in software mode, so a keep-alive
    # would fail and re-apply; in Onboard mode a quiet pass is the read alone
    eng._cfg = _cfg(mode="onboard")
    eng._applied_mode = "onboard"

    assert eng._detect(eng._cfg) == []
    assert eng._receivers == {b"receiver": Children(NONE, NONE, NONE)}

    opener.children[1] = 0x1BAB     # the K100 RGB AIR wakes and is listed again
    assert eng._run_batch([], False) is True
    assert [key for key, *_ in eng._devs] == ["k100air-wl"]
    assert eng._receivers == {b"receiver": Children(_kids(1), _kids(1), NONE)}

    opened = len(opener.opens)
    assert eng._run_batch([], False) is True
    assert len(opener.opens) == opened + 1      # the read only: no detection, no apply
    assert [key for key, *_ in eng._devs] == ["k100air-wl"]


# -- the keyboard's stored effect ---------------------------------------------------------------

RED, GREEN = (255, 0, 0), (0, 255, 0)
HASH_A, HASH_B = "a" * 64, "b" * 64


def _result(verdict=ks.STORED, **changes):
    """A StoreResult as the light returns it; by default a static colour stored and confirmed."""
    fields = {"intent": ks.INTENT_STATIC, "verdict": verdict, "written": True, "write_status": 0,
              "found": "FF0000", "first_sent": True}
    fields.update(changes)
    return ks.StoreResult(**fields)


class KeyboardLight:
    """The keyboard with a stored effect: records calls as (name, args) like StoreLight.

    `store_effect` records ("store_effect", (intent,)), keeps its keyword arguments in `kwargs`,
    runs `during_store(kwargs)` when set, then raises `fail["store_effect"]` or returns `result`.
    """
    needs_keepalive = True

    def __init__(self, key="k100air", label="K100 RGB AIR", *, cable=True, result=None, calls=None):
        self.key, self.label, self.subtitle = key, label, "Keyboard · USB"
        self.can_store = cable
        self.store_needs_cable = not cable
        self.result = result or _result()
        self.calls = [] if calls is None else calls
        self.fail = {}
        self.kwargs = None
        self.during_store = None

    def _call(self, name, *args):
        self.calls.append((name, args))
        if name in self.fail:
            raise self.fail[name]

    def store_effect(self, intent, **kwargs):
        self.kwargs = kwargs
        self.calls.append(("store_effect", (intent,)))
        if self.during_store:
            self.during_store(kwargs)
        if "store_effect" in self.fail:
            raise self.fail["store_effect"]
        return self.result

    def set_color(self, rgb):
        self._call("set_color", rgb)

    def release(self):
        self._call("release")

    def keepalive(self):
        self._call("keepalive")

    def close(self):
        pass


def _keyboard_engine(*lights, cfg=None, rgb=()):
    """An engine holding `lights` (a cabled keyboard by default) whose process list holds `rgb`."""
    eng = _engine_with(*(lights or (KeyboardLight(),)), cfg=cfg if cfg is not None else _cfg(color="FF0000"))
    eng._other_rgb = lambda: list(rgb)
    return eng


def _kb_outcome(*, id=0, ok, attempted, stored, error, action="store", verdict, written, found=None,
                other_sha256=None, copy_path=None, wait_s=0, restore_failed=False):
    return {"id": id, "key": "k100air", "label": "K100 RGB AIR", "ok": ok, "attempted": attempted,
            "stored": stored, "error": error, "restore_failed": restore_failed, "action": action,
            "verdict": verdict, "written": written, "found": found, "other_sha256": other_sha256,
            "copy_path": copy_path, "wait_s": wait_s}


def _refused(error, action="store", id=0):
    return _kb_outcome(id=id, ok=False, attempted=False, stored=None, error=error, action=action,
                       verdict=ks.REFUSED, written=False)


def test_keyboard_store_calls_and_put_back(monkeypatch):
    _no_sleep(monkeypatch)
    calls = []
    kb = KeyboardLight(calls=calls)
    hub = StoreLight("lnp", calls=calls)
    eng = _keyboard_engine(kb, hub)
    a, b = _cfg(color="FF0000"), _cfg(color="00FF00")

    assert eng._process([a, engine.StoreRequest("k100air", id=7), b]) is True

    assert calls == [("set_color", (RED,)), ("set_color", (RED,)),          # A on every light
                     ("store_effect", ("static",)), ("release", ()), ("set_color", (RED,)),
                     ("set_color", (GREEN,)), ("set_color", (GREEN,))]      # then B on every light
    assert kb.kwargs == {"rgb": RED, "replace_sha256": None, "copy_folder": eng._copy_folder,
                         "should_stop": eng._stop.is_set, "note": eng._note_time}
    assert eng.take_outcomes() == [_kb_outcome(id=7, ok=True, attempted=True, stored="FF0000", error=None,
                                               verdict=ks.STORED, written=True, found="FF0000", wait_s=30)]
    assert eng._reapply_due is False


def test_the_keyboard_stores_the_colour_after_brightness(monkeypatch):
    _no_sleep(monkeypatch)
    kb = KeyboardLight()
    eng = _keyboard_engine(kb, cfg=_cfg(color="FF2000", brightness=50, devices={"k100air": {"brightness": 50}}))

    eng._process([engine.StoreRequest("k100air")])

    assert kb.kwargs["rgb"] == (63, 8, 0)
    assert kb.calls == [("store_effect", ("static",)), ("release", ()), ("set_color", ((63, 8, 0),))]


def test_put_back_after_a_refusal_that_sent_packets(monkeypatch):
    _no_sleep(monkeypatch)
    reason = "firmware 5.13.81 needed, this keyboard has 5.13.82"
    kb = KeyboardLight(result=_result(ks.REFUSED, written=False, write_status=None, found=None, reason=reason))
    eng = _keyboard_engine(kb)

    eng._process([engine.StoreRequest("k100air", id=2)])

    assert kb.calls == [("store_effect", ("static",)), ("release", ()), ("set_color", (RED,))]
    assert eng.take_outcomes() == [_refused(reason, id=2)]
    assert eng._reapply_due is False


def test_no_put_back_when_nothing_was_sent(monkeypatch):
    _no_sleep(monkeypatch)
    kb = KeyboardLight(result=_result(ks.REFUSED, written=False, write_status=None, found=None,
                                      reason="the keyboard did not answer", first_sent=False))
    eng = _keyboard_engine(kb)

    eng._process([engine.StoreRequest("k100air")])

    assert kb.calls == [("store_effect", ("static",))]
    assert eng.take_outcomes() == [_refused("the keyboard did not answer")]
    assert eng._reapply_due is False


@pytest.mark.parametrize("request_, intent, action", [
    (engine.StoreRequest("k100air", rainbow=True), "factory", "factory"),
    (engine.StoreRequest("k100air", read_only=True), "read", "read"),
])
def test_put_back_in_onboard_mode_is_release_only(monkeypatch, request_, intent, action):
    _no_sleep(monkeypatch)
    written = intent == "factory"
    verdict = ks.STORED if written else ks.READ
    kb = KeyboardLight(result=_result(verdict, intent=intent, written=written, found="factory"))
    eng = _keyboard_engine(kb, cfg=_cfg(mode="onboard"))

    eng._process([request_])

    assert kb.calls == [("store_effect", (intent,)), ("release", ())]
    assert kb.kwargs["rgb"] is None
    assert eng.take_outcomes() == [_kb_outcome(ok=True, attempted=written, stored="factory", error=None,
                                               action=action, verdict=verdict, written=written, found="factory",
                                               wait_s=30 if written else 0)]


def test_store_effect_raising_is_written(monkeypatch, caplog):
    _no_sleep(monkeypatch)
    kb = KeyboardLight()
    kb.fail["store_effect"] = RuntimeError("secret bytes 08 06 01")
    eng = _keyboard_engine(kb)

    with caplog.at_level(logging.INFO, logger=engine.log.name):
        eng._process([engine.StoreRequest("k100air")])

    assert kb.calls == [("store_effect", ("static",)), ("release", ()), ("set_color", (RED,))]
    [outcome] = eng.take_outcomes()
    assert outcome == _kb_outcome(ok=False, attempted=True, stored=None, error="internal error",
                                  verdict=ks.NOT_VERIFIED, written=True, found="unknown", wait_s=30)
    assert "secret" not in caplog.text and "RuntimeError" in caplog.text


@pytest.mark.parametrize("verdict, written, found, reason, other, ok, error", [
    (ks.STORED, True, "00FF00", None, None, True, None),
    (ks.ALREADY, False, "00FF00", None, None, True, None),
    (ks.READ, False, "other", None, None, True, None),
    (ks.UNCONFIRMED, True, "00FF00", None, None, False, "stored, not confirmed"),
    (ks.REJECTED, True, "FF0000", None, None, False, "refused by keyboard"),
    (ks.NOT_TAKEN, True, "FF0000", None, None, False, "not taken"),
    (ks.CHANGED, True, "unrecognised", None, None, False, "changed"),
    (ks.NOT_VERIFIED, True, "unknown", None, None, False, "not verified"),
    (ks.NEEDS_CONFIRMATION, False, "other", None, HASH_A, False, "needs confirmation"),
    (ks.NEEDS_CONFIRMATION, False, "other", "the keyboard's effect changed since you confirmed", HASH_B, False,
     "the keyboard's effect changed since you confirmed"),
    (ks.REFUSED, False, "other", "could not save a copy of the keyboard's effect", None, False,
     "could not save a copy of the keyboard's effect"),
])
def test_the_outcome_follows_the_result(monkeypatch, verdict, written, found, reason, other, ok, error):
    _no_sleep(monkeypatch)
    kb = KeyboardLight(result=_result(verdict, written=written, write_status=0 if written else None, found=found,
                                      reason=reason, other_sha256=other, copy_path=None))
    eng = _keyboard_engine(kb)

    eng._process([engine.StoreRequest("k100air", id=4)])

    assert eng.take_outcomes() == [_kb_outcome(
        id=4, ok=ok, attempted=written, stored=found if ok else None, error=error, verdict=verdict,
        written=written, found=found, other_sha256=other, wait_s=30 if written else 0)]


def test_the_copy_path_is_passed_on(monkeypatch):
    _no_sleep(monkeypatch)
    path = r"C:\somewhere\keyboard-effect-20261202-131415.bin"
    kb = KeyboardLight(result=_result(found="00FF00", copy_path=path))
    eng = _keyboard_engine(kb)

    eng._process([engine.StoreRequest("k100air", replace_sha256=HASH_A)])

    [outcome] = eng.take_outcomes()
    assert (outcome["ok"], outcome["copy_path"]) == (True, path)


@pytest.mark.parametrize("lights, request_, mode, rgb, error", [
    ((KeyboardLight("k100air-wl", cable=False),), engine.StoreRequest("k100air-wl"), "colour", (),
     "connect the keyboard by its USB cable"),
    ((KeyboardLight("k100air-wl", cable=False),), engine.StoreRequest("k100air-wl", read_only=True), "onboard",
     (), "connect the keyboard by its USB cable"),
    ((KeyboardLight(), KeyboardLight()), engine.StoreRequest("k100air"), "colour", (),
     "more than one K100 RGB AIR is connected"),
    ((KeyboardLight(),), engine.StoreRequest("k100air"), "colour", ("otherrgb.exe",),
     "close other RGB software first (found: otherrgb.exe)"),
    ((KeyboardLight(),), engine.StoreRequest("k100air", rainbow=True), "colour", ("otherrgb.exe", "otherrgb2.exe"),
     "close other RGB software first (found: otherrgb.exe, otherrgb2.exe)"),
    ((KeyboardLight(),), engine.StoreRequest("k100air", read_only=True), "colour", OSError("no list"),
     "could not check for other RGB software"),
    ((KeyboardLight(),), engine.StoreRequest("k100air"), "colour", RuntimeError("raw text"),
     "could not check for other RGB software"),
    ((KeyboardLight(),), engine.StoreRequest("k100air"), "onboard", (),
     "not available in Onboard effects mode"),
    # the order: Onboard, then two keyboards, then the process list
    ((KeyboardLight(), KeyboardLight()), engine.StoreRequest("k100air"), "onboard", ("otherrgb.exe",),
     "not available in Onboard effects mode"),
    ((KeyboardLight(), KeyboardLight()), engine.StoreRequest("k100air"), "colour", OSError("no list"),
     "more than one K100 RGB AIR is connected"),
])
def test_refusals_touch_no_light(monkeypatch, caplog, lights, request_, mode, rgb, error):
    _no_sleep(monkeypatch)
    for light in lights:
        light.calls.clear()
    eng = _keyboard_engine(*lights, cfg=_cfg(mode=mode))
    looked = []

    def other_rgb():
        looked.append(1)
        if isinstance(rgb, Exception):
            raise rgb
        return list(rgb)
    eng._other_rgb = other_rgb

    with caplog.at_level(logging.INFO, logger=engine.log.name):
        eng._process([request_])

    assert all(light.calls == [] for light in lights)
    [outcome] = eng.take_outcomes()
    action = "read" if request_.read_only else "factory" if request_.rainbow else "store"
    assert outcome == {**_refused(error, action), "key": request_.key}
    assert eng._reapply_due is False
    assert eng._store_wait == engine.STOP_WAIT_WHILE_STORING
    # the process list is looked at only when nothing before it refused
    assert len(looked) == (1 if "software" in error else 0)
    k100_lines = [r.getMessage() for r in caplog.records if r.getMessage().startswith("k100air store:")]
    if "cable" in error:
        # the wireless row's request is no keyboard store: the design's trial checks for no such line
        assert k100_lines == []
        assert [r.getMessage() for r in caplog.records if r.levelno >= logging.INFO] == [
            f"store on K100 RGB AIR failed: {error}"]
    else:
        # one line per keyboard request: the k100air line, not the generic store line
        assert [r.getMessage() for r in caplog.records if r.levelno >= logging.INFO] == [
            f"k100air store: action={action} verdict=refused written=False status=None reason={error} copy=None"]


def test_read_only_and_replace_are_passed(monkeypatch):
    _no_sleep(monkeypatch)
    kb = KeyboardLight()
    eng = _keyboard_engine(kb)

    kb.result = _result(ks.READ, intent="read", written=False, write_status=None, found="other")
    eng._process([engine.StoreRequest("k100air", read_only=True)])
    assert kb.calls[0] == ("store_effect", ("read",))
    assert (kb.kwargs["rgb"], kb.kwargs["replace_sha256"]) == (None, None)

    kb.calls.clear()
    eng._process([engine.StoreRequest("k100air", rainbow=True, read_only=True)])   # read wins
    assert kb.calls[0] == ("store_effect", ("read",))

    kb.calls.clear()
    # writes nothing, so the factory request right after it is not held by the engine's 30 s
    kb.result = _result(ks.ALREADY, written=False, write_status=None)
    eng._process([engine.StoreRequest("k100air", replace_sha256=HASH_A)])
    assert kb.calls[0] == ("store_effect", ("static",))
    assert (kb.kwargs["rgb"], kb.kwargs["replace_sha256"]) == (RED, HASH_A)

    kb.calls.clear()
    eng._process([engine.StoreRequest("k100air", rainbow=True, replace_sha256=HASH_B)])
    assert kb.calls[0] == ("store_effect", ("factory",))
    assert (kb.kwargs["rgb"], kb.kwargs["replace_sha256"]) == (None, HASH_B)

    assert [o["action"] for o in eng.take_outcomes()] == ["read", "read", "store", "factory"]


def test_request_store_carries_read_only_and_replace():
    eng = engine.Engine()

    assert eng.request_store("k100air", read_only=True) == 1
    assert eng.request_store("k100air", rainbow=True, replace_sha256=HASH_A) == 2

    assert eng._q.get_nowait() == engine.StoreRequest("k100air", False, 1, True, None)
    assert eng._q.get_nowait() == engine.StoreRequest("k100air", rainbow=True, id=2, read_only=False,
                                                      replace_sha256=HASH_A)


def test_should_stop_is_the_stop_flag(monkeypatch):
    _no_sleep(monkeypatch)
    kb = KeyboardLight()
    eng = _keyboard_engine(kb)
    seen = []

    def during(kwargs):
        seen.append(kwargs["should_stop"]())
        eng._stop.set()
        seen.append(kwargs["should_stop"]())
    kb.during_store = during

    eng._handle_request(engine.StoreRequest("k100air"))

    assert kb.kwargs["should_stop"] == eng._stop.is_set
    assert seen == [False, True]
    # a store that has begun is not cut short by the engine: the put-back still runs
    assert kb.calls == [("store_effect", ("static",)), ("release", ()), ("set_color", (RED,))]


@pytest.mark.parametrize("mode, put_back", [
    ("colour", [("release", ()), ("note", ()), ("set_color", (RED,)), ("note", ())]),
    ("off", [("release", ()), ("note", ()), ("set_color", ((0, 0, 0),)), ("note", ())]),
    ("onboard", [("release", ()), ("note", ())]),
])
def test_note_is_the_engine_note(monkeypatch, mode, put_back):
    _no_sleep(monkeypatch)
    calls = []
    kb = KeyboardLight(calls=calls)
    eng = _keyboard_engine(kb, cfg=_cfg(color="FF0000", mode=mode))

    def note():
        calls.append(("note", ()))
    eng._note_time = note

    eng._handle_request(engine.StoreRequest("k100air", rainbow=mode == "onboard"))

    assert kb.kwargs["note"] is note
    # one note after each put-back call, then the request's own note after its outcome
    assert calls == [("store_effect", ("factory" if mode == "onboard" else "static",)), *put_back, ("note", ())]


def test_the_store_passes_the_engine_note_itself():
    eng = _keyboard_engine()
    kb = eng._devs[0][3]

    eng._handle_request(engine.StoreRequest("k100air"))

    assert kb.kwargs["note"] == eng._note_time
    assert kb.kwargs["note"].__self__ is eng


class StepClock:
    """Stands in for the engine module's `time`: both clocks move only when told."""

    def __init__(self):
        self.mono, self.wall = 1000.0, 1_800_000_000.0

    def monotonic(self):
        return self.mono

    def time(self):
        return self.wall

    def advance(self, s):
        self.mono += s
        self.wall += s


@pytest.mark.parametrize("noted, slept", [(True, False), (False, True)])
def test_a_long_keyboard_store_is_not_taken_for_a_sleep(monkeypatch, noted, slept):
    # the worst case is about 66 s; with the store's notes no gap between two notes reaches 20 s
    clock = StepClock()
    monkeypatch.setattr(engine, "time", clock)
    kb = KeyboardLight()
    eng = _keyboard_engine(kb)

    def during(kwargs):
        for _ in range(6):              # 6 x 10 s inside the store
            clock.advance(10)
            if noted:
                kwargs["note"]()
    kb.during_store = during
    kb.set_color = lambda rgb: clock.advance(5)     # a slow put-back
    eng._note_time()                    # the note the loop makes before the batch

    eng._handle_request(engine.StoreRequest("k100air"))

    assert eng._slept_seen is slept


def test_stop_waits_70_s_during_a_keyboard_store(monkeypatch):
    # the brief said 60 s; the controller's ruling after the read-back gained its 10 s limit is 70 s
    _no_sleep(monkeypatch)
    kb = KeyboardLight()
    eng = _keyboard_engine(kb)
    eng._thread = JoinRecorder()
    seen = []

    def during(kwargs):
        seen.append((eng._store_in_progress, eng._store_wait))
        eng.stop()
    kb.during_store = during

    eng._handle_request(engine.StoreRequest("k100air"))

    assert seen == [(True, 70)]
    assert eng._thread.timeouts == [70]
    assert engine.KEYBOARD_STOP_WAIT == 70


def test_stop_during_a_keyboard_refusal_waits_10_s(monkeypatch):
    _no_sleep(monkeypatch)
    eng = _keyboard_engine()
    eng._thread = JoinRecorder()

    def other_rgb():
        eng.stop()
        return ["otherrgb.exe"]
    eng._other_rgb = other_rgb

    eng._handle_request(engine.StoreRequest("k100air"))

    assert eng._thread.timeouts == [10]


@pytest.mark.parametrize("fail", [None, "store_effect", "release"])
def test_stop_wait_back_to_10_after_it(monkeypatch, fail):
    _no_sleep(monkeypatch)
    kb = KeyboardLight()
    if fail:
        kb.fail[fail] = OSError("gone")
    eng = _keyboard_engine(kb)
    eng._thread = JoinRecorder()

    eng._handle_request(engine.StoreRequest("k100air"))
    assert (eng._store_in_progress, eng._store_wait) == (False, 10)

    eng._store_in_progress = True       # a hub store
    eng.stop()
    assert eng._thread.timeouts == [10]


def test_cable_only_and_keyboard_keys():
    k100, ironclaw = catalog.PRODUCTS[0], catalog.PRODUCTS[1]
    real =[lights_module.BragiLight(k100, b"cable", None),
            lights_module.BragiLight(k100, b"receiver", None, child=1),
            lights_module.BragiLight(ironclaw, b"mouse", None),
            lights_module.BragiLight(ironclaw, b"receiver", None, child=2)]
    eng = _engine_with(*real, StoreLight("lnp"), StoreLight("kb", can_store=False), StubLight("mm800"))

    assert [k for k, *_ in eng._devs][:4] == ["k100air", "k100air-wl", "ironclaw", "ironclaw-wl"]
    assert eng.cable_only() == {"k100air-wl"}
    assert eng.keyboard_keys() == {"k100air"}
    assert eng.storable() == {"k100air", "lnp"}
    assert _engine_with().cable_only() == set() and _engine_with().keyboard_keys() == set()


def test_engine_defaults_for_the_keyboard_store(monkeypatch, tmp_path):
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    eng = engine.Engine()

    assert eng._copy_folder == tmp_path / "LeanRGBControl"
    assert not eng._copy_folder.exists()
    assert eng._other_rgb is winutil.other_rgb_programs
    assert eng._store_wait == engine.STOP_WAIT_WHILE_STORING == 10
    assert engine.KEYBOARD_WAIT_S == 30


@pytest.mark.parametrize("fail", ["release", "set_color"])
def test_put_back_failure_sets_reapply_due(monkeypatch, caplog, fail):
    _no_sleep(monkeypatch)
    kb = KeyboardLight()
    kb.fail[fail] = OSError("unplugged")
    cfg = _cfg(color="FF0000")
    eng = _keyboard_engine(kb, cfg=cfg)
    eng._applied_mode = "colour"

    with caplog.at_level(logging.INFO, logger=engine.log.name):
        eng._process([engine.StoreRequest("k100air")])

    # each step of the put-back is tried, also after a failed hand-back
    assert kb.calls == [("store_effect", ("static",)), ("release", ()), ("set_color", (RED,))]
    assert eng.take_outcomes() == [_kb_outcome(ok=True, attempted=True, stored="FF0000", error=None,
                                               verdict=ks.STORED, written=True, found="FF0000", wait_s=30,
                                               restore_failed=True)]
    assert eng._reapply_due is True
    warnings = [r for r in caplog.records if r.levelno == logging.WARNING]
    assert len(warnings) == 1 and "unplugged" in warnings[0].getMessage()

    calls = _record_timeout_pass(monkeypatch, eng)
    kb.calls.clear()
    assert eng._run_batch([], slept=False) is True
    assert calls == [("sleep", 2), ("_apply", cfg, True)]      # re-detect and apply every device
    assert kb.calls == []                                       # nothing is stored again


def test_one_k100_log_line_per_keyboard_request(monkeypatch, caplog):
    _no_sleep(monkeypatch)
    path = r"C:\x\keyboard-effect-20261202-131415.bin"
    kb = KeyboardLight(result=_result(write_status=0, copy_path=path))
    eng = _keyboard_engine(kb)

    with caplog.at_level(logging.INFO, logger=engine.log.name):
        eng._process([engine.StoreRequest("k100air", replace_sha256=HASH_A)])

    lines = [r.getMessage() for r in caplog.records if r.levelno >= logging.INFO]
    assert lines == [f"k100air store: action=store verdict=stored written=True status=0 reason=None copy={path}"]
    assert HASH_A not in caplog.text


@pytest.mark.parametrize("verdict, written", [(ks.READ, False), (ks.ALREADY, False), (ks.NOT_VERIFIED, True)])
def test_no_generic_store_line_for_a_keyboard_request(monkeypatch, caplog, verdict, written):
    # the generic "stored X on ..." line would claim a write for a Read or "already holds"
    _no_sleep(monkeypatch)
    kb = KeyboardLight(result=_result(verdict, written=written, write_status=None, found="004DFF"))
    eng = _keyboard_engine(kb)

    with caplog.at_level(logging.INFO, logger=engine.log.name):
        eng._process([engine.StoreRequest("k100air", read_only=verdict == ks.READ)])

    lines = [r.getMessage() for r in caplog.records if r.levelno >= logging.INFO]
    assert len(lines) == 1 and lines[0].startswith("k100air store:")
    assert f"verdict={verdict} written={written}" in lines[0]


def test_a_keyboard_request_that_raises_before_its_line_logs_the_generic_line(monkeypatch, caplog):
    # never only a traceback: the generic line stands in for the k100air line that was not logged
    _no_sleep(monkeypatch)
    kb = KeyboardLight()
    eng = _keyboard_engine(kb)

    def broken(cfg, keys):
        raise KeyError("color")
    monkeypatch.setattr(engine, "effective_colours", broken)

    with caplog.at_level(logging.INFO, logger=engine.log.name):
        eng._process([engine.StoreRequest("k100air", id=8)])

    assert kb.calls == []
    assert eng.take_outcomes() == [_refused("'color'", id=8)]
    assert [r.getMessage() for r in caplog.records if r.levelno == logging.INFO] == [
        "store on K100 RGB AIR failed: 'color'"]
    assert [r.getMessage() for r in caplog.records if r.levelno == logging.ERROR] == [
        "store on k100air failed unexpectedly"]


def test_hub_requests_log_the_generic_line_as_before(monkeypatch, caplog):
    _no_sleep(monkeypatch)
    hub = StoreLight("lnp")
    eng = _engine_with(hub, cfg=_cfg(color="FF0000"))
    _no_detection(monkeypatch, eng)

    with caplog.at_level(logging.INFO, logger=engine.log.name):
        eng._process([engine.StoreRequest("lnp"), engine.StoreRequest("lt100")])

    assert [r.getMessage() for r in caplog.records if r.levelno >= logging.INFO] == [
        "stored FF0000 on LNP", "store on lt100 failed: device not attached"]


@pytest.mark.parametrize("key", ["k100air", "k100air-wl"])
@pytest.mark.parametrize("flags", [{}, {"rainbow": True}, {"read_only": True}])
def test_a_keyboard_request_with_no_keyboard_attached_names_the_keyboard(monkeypatch, caplog, key, flags):
    _no_sleep(monkeypatch)
    hub = StoreLight("lnp")
    eng = _engine_with(hub, cfg=_cfg(color="FF0000"))
    _no_detection(monkeypatch, eng)
    eng._other_rgb = lambda: pytest.fail("no process list for a keyboard that is not there")

    with caplog.at_level(logging.INFO, logger=engine.log.name):
        eng._process([engine.StoreRequest(key, id=3, **flags)])

    assert hub.calls == []
    assert eng.take_outcomes() == [_outcome(key, key, False, False, None, "the keyboard is not connected", id=3)]
    assert [r.getMessage() for r in caplog.records if r.levelno >= logging.INFO] == [
        f"store on {key} failed: the keyboard is not connected"]


def test_a_hub_request_with_nothing_attached_still_says_device_not_attached(monkeypatch):
    _no_sleep(monkeypatch)
    kb = KeyboardLight()
    eng = _keyboard_engine(kb)
    _no_detection(monkeypatch, eng)

    eng._process([engine.StoreRequest("lnp", id=1), engine.StoreRequest("ironclaw", id=2)])

    assert kb.calls == []
    assert eng.take_outcomes() == [_outcome("lnp", "lnp", False, False, None, "device not attached", id=1),
                                   _outcome("ironclaw", "ironclaw", False, False, None, "device not attached", id=2)]


def test_copy_folder_is_public_and_read_only(monkeypatch, tmp_path):
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    eng = engine.Engine()

    assert eng.copy_folder == engine._data_folder() == tmp_path / "LeanRGBControl"
    assert eng.copy_folder == eng._copy_folder
    with pytest.raises(AttributeError):
        eng.copy_folder = tmp_path


def test_store_kinds_come_from_one_look_at_the_device_list():
    k100, ironclaw = catalog.PRODUCTS[0], catalog.PRODUCTS[1]
    real = [lights_module.BragiLight(k100, b"cable", None),
            lights_module.BragiLight(k100, b"receiver", None, child=1),
            lights_module.BragiLight(ironclaw, b"mouse", None)]
    eng = _engine_with(*real, StoreLight("lnp"), StoreLight("kb", can_store=False))

    assert eng.store_kinds() == ({"k100air", "lnp"}, {"k100air-wl"}, {"k100air"})
    assert eng.store_kinds() == (eng.storable(), eng.cable_only(), eng.keyboard_keys())
    assert _engine_with().store_kinds() == (set(), set(), set())

    class OneLook(list):
        looks = 0

        def __iter__(self):
            OneLook.looks += 1
            return super().__iter__()
    eng._devs = OneLook(eng._devs)
    eng.store_kinds()
    assert OneLook.looks == 1


# -- the engine's own 30 s between two keyboard writes ------------------------------------------

WAIT_REASON = "wait 30 seconds after a store before storing again"


def _clocked_keyboard_engine(monkeypatch, *lights):
    clock = StepClock()
    monkeypatch.setattr(engine, "time", clock)
    eng = _keyboard_engine(*lights)
    looked = []

    def other_rgb():
        looked.append(clock.mono)
        return []
    eng._other_rgb = other_rgb
    return clock, eng, looked


@pytest.mark.parametrize("second", [engine.StoreRequest("k100air", id=2),
                                    engine.StoreRequest("k100air", rainbow=True, id=2),
                                    engine.StoreRequest("k100air", replace_sha256=HASH_A, id=2),
                                    engine.StoreRequest("k100air", rainbow=True, replace_sha256=HASH_A, id=2)])
def test_a_second_write_within_30_s_is_refused_before_anything_is_sent(monkeypatch, caplog, second):
    kb = KeyboardLight()
    clock, eng, looked = _clocked_keyboard_engine(monkeypatch, kb)
    eng._process([engine.StoreRequest("k100air", id=1)])
    assert eng.take_outcomes()[0]["written"] is True
    kb.calls.clear()
    looked.clear()

    clock.advance(29)
    with caplog.at_level(logging.INFO, logger=engine.log.name):
        eng._process([second])

    assert kb.calls == []
    assert looked == []                     # the process list is not read for a request refused anyway
    action = "factory" if second.rainbow else "store"
    assert eng.take_outcomes() == [_refused(WAIT_REASON, action, id=2)]
    # the 29 s step of the test clock is also noted as a gap; only the store lines count here
    assert [r.getMessage() for r in caplog.records if r.levelno >= logging.INFO and "store" in r.getMessage()] == [
        f"k100air store: action={action} verdict=refused written=False status=None reason={WAIT_REASON} copy=None"]
    assert engine.KEYBOARD_WAIT_S == 30 and str(engine.KEYBOARD_WAIT_S) in WAIT_REASON


@pytest.mark.parametrize("after", [30, 30.5, 100])
def test_a_second_write_30_s_or_later_runs(monkeypatch, after):
    kb = KeyboardLight()
    clock, eng, looked = _clocked_keyboard_engine(monkeypatch, kb)
    eng._process([engine.StoreRequest("k100air", id=1)])
    kb.calls.clear()

    clock.advance(after)
    eng._process([engine.StoreRequest("k100air", id=2)])

    assert kb.calls[0] == ("store_effect", ("static",))
    assert [o["error"] for o in eng.take_outcomes()] == [None, None]
    assert len(looked) == 2


def test_a_read_1_s_after_a_write_runs(monkeypatch):
    kb = KeyboardLight()
    clock, eng, looked = _clocked_keyboard_engine(monkeypatch, kb)
    eng._process([engine.StoreRequest("k100air", id=1)])
    kb.calls.clear()
    kb.result = _result(ks.READ, intent="read", written=False, write_status=None, found="FF0000")

    clock.advance(1)
    eng._process([engine.StoreRequest("k100air", read_only=True, id=2)])

    assert kb.calls[0] == ("store_effect", ("read",))
    assert eng.take_outcomes()[1]["verdict"] == ks.READ
    # a read writes nothing: it does not start a new 30 s either
    kb.result = _result()
    clock.advance(28)                       # 29 s after the write
    eng._process([engine.StoreRequest("k100air", id=3)])
    assert eng.take_outcomes()[0]["error"] == WAIT_REASON
    clock.advance(1)
    eng._process([engine.StoreRequest("k100air", id=4)])
    assert eng.take_outcomes()[0]["error"] is None


@pytest.mark.parametrize("first", [
    _result(ks.REFUSED, written=False, write_status=None, found=None, reason="the keyboard did not answer"),
    _result(ks.ALREADY, written=False, write_status=None, found="FF0000"),
    _result(ks.NEEDS_CONFIRMATION, written=False, write_status=None, found="other", other_sha256=HASH_A),
])
def test_a_store_that_wrote_nothing_does_not_start_the_30_s(monkeypatch, first):
    kb = KeyboardLight(result=first)
    clock, eng, looked = _clocked_keyboard_engine(monkeypatch, kb)
    eng._process([engine.StoreRequest("k100air", id=1)])
    kb.result = _result()

    clock.advance(1)
    eng._process([engine.StoreRequest("k100air", id=2)])

    assert [c for c in kb.calls if c[0] == "store_effect"] == [("store_effect", ("static",))] * 2
    assert eng.take_outcomes()[1]["error"] is None


def test_an_engine_refusal_does_not_start_the_30_s(monkeypatch):
    kb = KeyboardLight()
    clock, eng, looked = _clocked_keyboard_engine(monkeypatch, kb)
    eng._other_rgb = lambda: ["otherrgb.exe"]
    eng._process([engine.StoreRequest("k100air", id=1)])
    eng._other_rgb = lambda: []

    clock.advance(1)
    eng._process([engine.StoreRequest("k100air", id=2)])

    assert kb.calls[0] == ("store_effect", ("static",))
    assert [o["error"] for o in eng.take_outcomes()] == ["close other RGB software first (found: otherrgb.exe)", None]


@pytest.mark.parametrize("verdict", [ks.NOT_VERIFIED, ks.REJECTED, ks.NOT_TAKEN, ks.CHANGED, ks.UNCONFIRMED])
def test_every_store_that_wrote_starts_the_30_s(monkeypatch, verdict):
    kb = KeyboardLight(result=_result(verdict, found="unknown"))
    clock, eng, looked = _clocked_keyboard_engine(monkeypatch, kb)
    eng._process([engine.StoreRequest("k100air", id=1)])
    kb.result = _result()

    clock.advance(10)
    eng._process([engine.StoreRequest("k100air", id=2)])

    assert [c for c in kb.calls if c[0] == "store_effect"] == [("store_effect", ("static",))]
    assert eng.take_outcomes()[1]["error"] == WAIT_REASON


def test_a_store_whose_light_raised_starts_the_30_s(monkeypatch):
    kb = KeyboardLight()
    kb.fail["store_effect"] = RuntimeError("broken")
    clock, eng, looked = _clocked_keyboard_engine(monkeypatch, kb)
    eng._process([engine.StoreRequest("k100air", id=1)])
    del kb.fail["store_effect"]

    clock.advance(5)
    eng._process([engine.StoreRequest("k100air", rainbow=True, id=2)])

    assert [c for c in kb.calls if c[0] == "store_effect"] == [("store_effect", ("static",))]
    first, second = eng.take_outcomes()
    assert first["written"] is True and second == _refused(WAIT_REASON, "factory", id=2)


def test_the_30_s_is_shared_by_the_cable_and_the_wireless_key(monkeypatch):
    # the record is kept by settings key; a light keyed "k100air-wl" that could store stands in
    kb = KeyboardLight()
    clock, eng, looked = _clocked_keyboard_engine(monkeypatch, kb)
    eng._process([engine.StoreRequest("k100air", id=1)])
    other = KeyboardLight("k100air-wl")
    eng._devs = [(other.key, other.label, other.subtitle, other)]

    clock.advance(20)
    eng._process([engine.StoreRequest("k100air-wl", id=2)])

    assert other.calls == []
    assert eng.take_outcomes()[1]["error"] == WAIT_REASON


@pytest.mark.parametrize("flags", [{"read_only": True}, {"replace_sha256": HASH_A},
                                   {"read_only": True, "rainbow": True}, {"replace_sha256": HASH_A, "rainbow": True}])
@pytest.mark.parametrize("mode", ["colour", "onboard"])
def test_a_hub_never_takes_a_read_or_replace_request(monkeypatch, flags, mode):
    # "read only" writes nothing: a hub, which has nothing to read, is refused and not touched
    _no_sleep(monkeypatch)
    hub = StoreLight("lnp")
    eng = _engine_with(hub, cfg=_cfg(color="FF0000", mode=mode))
    _no_detection(monkeypatch, eng)

    eng._process([engine.StoreRequest("lnp", id=6, **flags)])

    assert hub.calls == []
    assert eng.take_outcomes() == [_outcome("lnp", "LNP", False, False, None,
                                            "this device has nothing to read or replace", id=6)]
    assert eng._reapply_due is False


def test_hub_store_outcomes_leave_the_keyboard_fields_unset(monkeypatch):
    _no_sleep(monkeypatch)
    hub = StoreLight("lnp")
    eng = _engine_with(hub, cfg=_cfg(color="FF0000"))
    eng._other_rgb = lambda: pytest.fail("a hub store does not look at the process list")
    seen = []
    record = hub._call

    def watch(name, *args):
        seen.append(eng._store_wait)
        record(name, *args)
    hub._call = watch

    eng._process([engine.StoreRequest("lnp")])

    assert hub.calls == [("store", (RED,)), ("set_color", (RED,))]
    assert seen == [10, 10]
    [outcome] = eng.take_outcomes()
    assert {k: outcome[k] for k in HUB_FIELDS} == HUB_FIELDS
