"""The engine's loop with a fake clock and a scripted queue: a PC sleep is a long gap between two
time notes, never the length of the engine's own work."""
import logging
import queue
from copy import deepcopy

import pytest

from leanrgbcontrol import catalog, discovery, engine

EMPTY = object()    # a script step whose wait times out


class FakeClock:
    """Stands in for the engine module's `time`: a monotonic and a wall clock that move only when told."""

    def __init__(self):
        self.mono = 1000.0
        self.wall = 1_800_000_000.0
        self.slept = []

    def monotonic(self):
        return self.mono

    def time(self):
        return self.wall

    def sleep(self, s):
        self.slept.append(s)
        self.advance(s)

    def advance(self, s, *, monotonic=True):
        """Both clocks move by `s`; with monotonic=False only the wall clock (a sleep the monotonic
        clock did not count, or a clock change)."""
        self.wall += s
        if monotonic:
            self.mono += s


class ScriptQueue:
    """The engine's queue, played from a script of (advance, item) steps.

    `get` takes the next step, moves the clock by its advance and returns its item, or raises
    queue.Empty for EMPTY (a timeout pass). When the script is used up, `get` sets the stop flag
    and raises queue.Empty with no time passing, so the loop ends on the wait after the last step.
    """

    def __init__(self, clock, eng, script):
        self.clock, self.eng, self.script = clock, eng, list(script)

    def get(self, timeout=None):
        if not self.script:
            self.eng._stop.set()
            raise queue.Empty
        advance, item = self.script.pop(0)
        self.clock.advance(advance)
        if item is EMPTY:
            raise queue.Empty
        return item

    def get_nowait(self):
        if self.script and self.script[0][0] == 0 and self.script[0][1] is not EMPTY:
            return self.script.pop(0)[1]
        raise queue.Empty

    def put(self, item):
        self.script.append((0, item))


class Light:
    """A light that records its calls, as (name, key), into the list `make_engine` shares with it.

    `on_call(name, n)` runs after each call, n counting that name's calls on this light from 1; it
    may move the clock to stand for a slow device or a sleep.
    """
    needs_keepalive = True

    def __init__(self, key, *, on_call=None, can_store=False):
        self.key, self.label, self.subtitle = key, key.upper(), "Device"
        self.can_store = can_store
        self.on_call = on_call
        self.calls = []
        self.counts = {}

    def _call(self, name):
        self.calls.append((name, self.key))
        n = self.counts[name] = self.counts.get(name, 0) + 1
        if self.on_call:
            self.on_call(name, n)

    def set_color(self, rgb):
        self._call("set_color")

    def keepalive(self):
        self._call("keepalive")

    def release(self):
        self._call("release")

    def store(self, rgb):
        self._call("store")

    def store_rainbow(self):
        self._call("store_rainbow")

    def close(self):
        pass


def make_engine(monkeypatch, script, *, lights=(), scan=None, fp=frozenset(), mode="colour"):
    """An engine whose `_run` plays `script`; returns (engine, clock, calls).

    The engine module's `time` is the fake clock. Each `discovery.scan` records ("scan",), takes
    0.03 s and returns `scan(settings)` when given, else the lights. The fingerprint is `fp`. Every
    settings dict in the script is used with its mode set to `mode`.
    """
    clock = FakeClock()
    calls = []
    monkeypatch.setattr(engine, "time", clock)
    for light in lights:
        light.calls = calls

    def recorded_scan(settings):
        calls.append(("scan",))
        clock.advance(0.03)
        return scan(settings) if scan else discovery.Scan(list(lights), {})

    monkeypatch.setattr(discovery, "scan", recorded_scan)
    eng = engine.Engine()
    monkeypatch.setattr(eng, "_fingerprint", lambda: fp)
    steps = [(advance, dict(item, mode=mode) if isinstance(item, dict) else item) for advance, item in script]
    eng._q = ScriptQueue(clock, eng, steps)
    return eng, clock, calls


S = (5, EMPTY)
cfg = deepcopy(engine.DEFAULT_CONFIG)
cfg2 = dict(deepcopy(engine.DEFAULT_CONFIG), color="FF0000")
SLEPT = ("re-applying (slept=True, keepalive failed=[], devices changed=False, wireless changed=False, "
         "restore failed=False)")
NO_ACTIVITY = "no engine activity for 3600 s (PC sleep or a stalled call); treating it as a wake"


def _lines(caplog, start):
    return [r.getMessage() for r in caplog.records if r.getMessage().startswith(start)]


def _run(eng, caplog):
    with caplog.at_level(logging.INFO, logger=engine.log.name):
        eng._run()


def test_no_light_does_not_repeat_detection(monkeypatch, caplog):
    eng, clock, calls = make_engine(monkeypatch, [(0, cfg), S, S, S, S])

    _run(eng, caplog)

    assert calls.count(("scan",)) == 10
    assert _lines(caplog, "re-applying") == []


def test_sleep_during_the_wait(monkeypatch, caplog):
    eng, clock, calls = make_engine(monkeypatch, [(0, cfg), S, (3600, EMPTY), S], lights=[Light("kb")])

    _run(eng, caplog)

    assert _lines(caplog, "re-applying") == [SLEPT]
    assert calls.count(("scan",)) == 2
    assert calls == [("scan",), ("set_color", "kb"),             # settings
                     ("keepalive", "kb"),                         # pass 1
                     ("keepalive", "kb"), ("scan",), ("set_color", "kb"),   # pass 2, after the long wait
                     ("keepalive", "kb")]                         # pass 3
    assert clock.slept == [2]


def test_sleep_only_the_wall_clock_shows(monkeypatch, caplog):
    def on_call(name, n):
        if name == "keepalive" and n == 2:
            clock.advance(3600, monotonic=False)
    eng, clock, calls = make_engine(monkeypatch, [(0, cfg), S, S, S], lights=[Light("kb", on_call=on_call)])

    _run(eng, caplog)

    assert _lines(caplog, "re-applying") == [SLEPT]
    assert calls == [("scan",), ("set_color", "kb"), ("keepalive", "kb"), ("keepalive", "kb"),
                     ("keepalive", "kb"), ("scan",), ("set_color", "kb")]    # pass 3 is the slept one
    assert _lines(caplog, "no engine activity") == [NO_ACTIVITY]


def test_wall_clock_moved_back_is_not_a_sleep(monkeypatch, caplog):
    def on_call(name, n):
        if name == "keepalive" and n == 2:
            clock.advance(-3600, monotonic=False)
    eng, clock, calls = make_engine(monkeypatch, [(0, cfg), S, S, S], lights=[Light("kb", on_call=on_call)])

    _run(eng, caplog)

    assert _lines(caplog, "re-applying") == []
    assert _lines(caplog, "no engine activity") == []
    assert calls.count(("scan",)) == 1


def test_sleep_during_a_detection(monkeypatch, caplog):
    def scan(settings):
        if calls.count(("scan",)) == 3:
            clock.advance(3600)
        return discovery.Scan([], {})
    eng, clock, calls = make_engine(monkeypatch, [(0, cfg), S, S], scan=scan)

    _run(eng, caplog)

    assert _lines(caplog, "re-applying") == [SLEPT]
    assert calls.count(("scan",)) == 20


def test_sleep_during_a_pause(monkeypatch, caplog):
    eng, clock, calls = make_engine(monkeypatch, [(0, cfg), S, S])

    def sleep(s):
        clock.slept.append(s)
        clock.advance(3600 if len(clock.slept) == 4 else s)
    monkeypatch.setattr(clock, "sleep", sleep)

    _run(eng, caplog)

    assert _lines(caplog, "re-applying") == [SLEPT]
    assert calls.count(("scan",)) == 20


SETTINGS = [(0, cfg)]
STORE = [(0, engine.StoreRequest("kb", id=1))]


@pytest.mark.parametrize("call, n, mode, script, expected", [
    ("set_color", 1, "colour", SETTINGS + [S, S, S], [
        ("scan",), ("set_color", "kb"),
        ("keepalive", "kb"), ("scan",), ("set_color", "kb"),
        ("keepalive", "kb"),
        ("keepalive", "kb")]),
    ("keepalive", 2, "colour", SETTINGS + [S, S, S], [
        ("scan",), ("set_color", "kb"),
        ("keepalive", "kb"),
        ("keepalive", "kb"),
        ("keepalive", "kb"), ("scan",), ("set_color", "kb")]),
    ("release", 1, "onboard", SETTINGS + [S, S, S], [
        ("scan",), ("release", "kb"),
        ("scan",), ("release", "kb")]),
    ("store", 1, "colour", SETTINGS + STORE + [S, S], [
        ("scan",), ("set_color", "kb"), ("store", "kb"), ("set_color", "kb"),
        ("keepalive", "kb"), ("scan",), ("set_color", "kb"),
        ("keepalive", "kb")]),
], ids=["set_color", "keepalive", "release", "store"])
def test_sleep_during_a_light_call(monkeypatch, caplog, call, n, mode, script, expected):
    def on_call(name, count):
        if name == call and count == n:
            clock.advance(3600)
    light = Light("kb", on_call=on_call, can_store=call == "store")
    eng, clock, calls = make_engine(monkeypatch, script, lights=[light], mode=mode)

    _run(eng, caplog)

    assert _lines(caplog, "re-applying") == [SLEPT]
    assert calls == expected      # the re-apply comes on the pass after the call
    if call == "store":
        [outcome] = eng.take_outcomes()
        assert (outcome["id"], outcome["ok"]) == (1, True)


def test_sleep_inside_the_fingerprint(monkeypatch, caplog):
    eng, clock, calls = make_engine(monkeypatch, [(0, cfg), S, S, S], lights=[Light("kb")])
    made = []

    def fingerprint():
        made.append(1)
        if len(made) == 3:      # 1st: the first apply's detection; 2nd: pass 1; 3rd: pass 2
            clock.advance(3600)
        return frozenset()
    monkeypatch.setattr(eng, "_fingerprint", fingerprint)

    _run(eng, caplog)

    assert _lines(caplog, "re-applying") == [SLEPT]
    assert calls == [("scan",), ("set_color", "kb"), ("keepalive", "kb"), ("keepalive", "kb"),
                     ("keepalive", "kb"), ("scan",), ("set_color", "kb")]    # pass 3 is the slept one


def test_sleep_inside_the_children_read(monkeypatch, caplog):
    fp = frozenset({(catalog.RECEIVER_IDS[0], 1, 0xFF42, b"r")})
    eng, clock, calls = make_engine(monkeypatch, [(0, cfg), S, S, S], lights=[Light("kb")], fp=fp)
    reads = []

    def receiver_children():
        reads.append(1)
        if len(reads) == 2:     # pass 2
            clock.advance(3600)
        return {}
    monkeypatch.setattr(discovery, "receiver_children", receiver_children)

    _run(eng, caplog)

    assert _lines(caplog, "re-applying") == [SLEPT]
    assert calls == [("scan",), ("set_color", "kb"), ("keepalive", "kb"), ("keepalive", "kb"),
                     ("keepalive", "kb"), ("scan",), ("set_color", "kb")]    # pass 3 is the slept one


def test_a_long_awake_batch_is_not_a_sleep(monkeypatch, caplog):
    def on_call(name, n):
        if name in ("keepalive", "set_color"):
            clock.advance(7)
    lights = [Light(key, on_call=on_call) for key in ("a", "b", "c")]
    eng, clock, calls = make_engine(monkeypatch, [(0, cfg), S, S, S, S], lights=lights)

    _run(eng, caplog)

    assert _lines(caplog, "re-applying") == []
    assert calls.count(("scan",)) == 1


def _slow_releases(monkeypatch):
    """Onboard mode, three lights whose release() takes 7 s each (pins the note after release)."""
    def on_call(name, n):
        if name == "release":
            clock.advance(7)
    lights = [Light(key, on_call=on_call) for key in ("a", "b", "c")]
    eng, clock, calls = make_engine(monkeypatch, [(0, cfg), S, S], lights=lights, mode="onboard")
    return eng


def _slow_scan_then_set_color(monkeypatch):
    """A scan that takes 15 s, then a set_color() that takes 7 s (pins the note after the scan)."""
    def on_call(name, n):
        if name == "set_color":
            clock.advance(7)
    kb = Light("kb", on_call=on_call)

    def scan(settings):
        clock.advance(15)
        return discovery.Scan([kb], {})
    eng, clock, calls = make_engine(monkeypatch, [(0, cfg), S, S], lights=[kb], scan=scan)
    return eng


def _slow_store_requests(monkeypatch):
    """Two store requests in one batch, 12 s each (pins the note in _handle_request)."""
    def on_call(name, n):
        if name == "store":
            clock.advance(12)
    kb = Light("kb", on_call=on_call, can_store=True)
    script = [(0, cfg), (5, engine.StoreRequest("kb", id=1)), (0, engine.StoreRequest("kb", id=2)), S]
    eng, clock, calls = make_engine(monkeypatch, script, lights=[kb])
    return eng


def _slow_fingerprint_with_no_light(monkeypatch):
    """No light; each timeout pass's fingerprint takes 16 s after the 5 s wait (pins the note
    before the queue wait)."""
    eng, clock, calls = make_engine(monkeypatch, [(0, cfg), S, S, S])

    def fingerprint():
        if eng._first_apply_done:
            clock.advance(16)
        return frozenset()
    monkeypatch.setattr(eng, "_fingerprint", fingerprint)
    return eng


def _slow_redetect_scan(monkeypatch):
    """A re-detect whose scan takes 19 s after the 2 s pause (pins the note after a pause)."""
    kb = Light("kb")

    def scan(settings):
        if calls.count(("scan",)) >= 2:
            clock.advance(19)
        return discovery.Scan([kb], {})
    eng, clock, calls = make_engine(monkeypatch, [(0, cfg), S, S], lights=[kb], scan=scan)
    # the second pass sees another fingerprint: one re-detect
    monkeypatch.setattr(eng, "_fingerprint",
                        lambda: frozenset() if calls.count(("keepalive", "kb")) < 1
                        else frozenset({(0x1B3B, 1, 0xFF42, b"c")}))
    return eng


@pytest.mark.parametrize("build", [
    _slow_releases, _slow_scan_then_set_color, _slow_store_requests, _slow_fingerprint_with_no_light,
    _slow_redetect_scan,
], ids=["release", "scan", "store-requests", "fingerprint-no-light", "redetect-scan"])
def test_slow_steps_are_not_a_sleep(monkeypatch, caplog, build):
    eng = build(monkeypatch)

    _run(eng, caplog)

    assert _lines(caplog, "no engine activity") == []
    assert [line for line in _lines(caplog, "re-applying") if line.startswith("re-applying (slept=True")] == []


@pytest.mark.parametrize("clock_moved, seconds, lines", [
    ("monotonic", 20, []), ("monotonic", 20.001, [SLEPT]),
    ("wall", 20, []), ("wall", 20.001, [SLEPT]),
])
def test_gap_boundary(monkeypatch, caplog, clock_moved, seconds, lines):
    if clock_moved == "monotonic":
        # the wait itself takes `seconds` on both clocks
        eng, clock, calls = make_engine(monkeypatch, [(0, cfg), (seconds, EMPTY), S], lights=[Light("kb")])
    else:
        # the wall clock runs `seconds` ahead of the monotonic one during the first keep-alive
        def on_call(name, n):
            if name == "keepalive" and n == 1:
                clock.advance(seconds, monotonic=False)
        eng, clock, calls = make_engine(monkeypatch, [(0, cfg), S, S], lights=[Light("kb", on_call=on_call)])

    _run(eng, caplog)

    assert _lines(caplog, "re-applying") == lines


def test_the_flag_is_used_once(monkeypatch, caplog):
    eng, clock, calls = make_engine(monkeypatch, [(0, cfg), (3600, EMPTY), S, S], lights=[Light("kb")])

    _run(eng, caplog)

    assert _lines(caplog, "re-applying") == [SLEPT]
    assert _lines(caplog, "no engine activity") == [NO_ACTIVITY]


def test_pause_calls_time_sleep_once(monkeypatch):
    eng, clock, calls = make_engine(monkeypatch, [])

    eng._pause(2)

    assert clock.slept == [2]


def test_slept_used_up_by_a_batch_with_settings(monkeypatch, caplog):
    eng, clock, calls = make_engine(monkeypatch, [(0, cfg), (3600, cfg2), S], lights=[Light("kb")])

    _run(eng, caplog)

    assert calls == [("scan",), ("set_color", "kb"),    # settings
                     ("set_color", "kb"),               # the new settings after the long wait: no scan
                     ("keepalive", "kb")]               # the last pass
    assert clock.slept == []
    assert _lines(caplog, "re-applying") == []


def test_a_long_wait_then_a_lone_store_request(monkeypatch, caplog):
    script = [(0, cfg), (3600, engine.StoreRequest("lnp", id=1))]
    eng, clock, calls = make_engine(monkeypatch, script, lights=[Light("lnp", can_store=True)])

    _run(eng, caplog)

    assert calls == [("scan",), ("set_color", "lnp"),                  # settings
                     ("scan",), ("set_color", "lnp"),                  # the re-apply after the wake
                     ("store", "lnp"), ("set_color", "lnp")]           # then the request
    assert clock.slept == [2]
    [outcome] = eng.take_outcomes()
    assert (outcome["id"], outcome["ok"]) == (1, True)


def test_a_later_settings_apply_with_no_light_detects_once(monkeypatch, caplog):
    eng, clock, calls = make_engine(monkeypatch, [(0, cfg), S, (5, cfg2), S])

    _run(eng, caplog)

    assert calls.count(("scan",)) == 11       # 10 for the first settings, 1 for the later ones
    assert clock.slept == [2] * 10


def test_a_device_arriving_during_a_later_settings_apply_with_no_light(monkeypatch, caplog):
    kb = Light("kb")

    def scan(settings):
        return discovery.Scan([kb] if calls.count(("scan",)) >= 12 else [], {})
    eng, clock, calls = make_engine(monkeypatch, [(0, cfg), S, (5, cfg2), S, S], lights=[kb], scan=scan)

    def fingerprint():
        # the device's interfaces are listed from the moment the second settings are applied,
        # but it does not answer that apply's one detection
        if eng._cfg is not None and eng._cfg["color"] == "FF0000":
            return frozenset({(0x1B3B, 1, 0xFF42, b"c")})
        return frozenset()
    monkeypatch.setattr(eng, "_fingerprint", fingerprint)

    _run(eng, caplog)

    [line] = _lines(caplog, "re-applying")
    assert "devices changed=True" in line
    assert calls.count(("scan",)) == 12
    assert calls[11:] == [("scan",), ("set_color", "kb"),      # the pass after the settings: re-detect
                          ("keepalive", "kb")]                 # the last pass: keep-alive only


def test_the_first_apply_keeps_its_tries(monkeypatch, caplog):
    kb = Light("kb")

    def scan(settings):
        return discovery.Scan([kb] if calls.count(("scan",)) >= 3 else [], {})
    eng, clock, calls = make_engine(monkeypatch, [(0, cfg)], lights=[kb], scan=scan)

    _run(eng, caplog)

    assert calls.count(("scan",)) == 3
    assert clock.slept == [2, 2]
    assert ("set_color", "kb") in calls


def _fp_changing_after_ten_scans(calls):
    """frozenset() while fewer than 10 scans were made, then one cable entry: the first apply
    remembers frozenset() and timeout pass 1 sees a change."""
    def fingerprint():
        return frozenset() if calls.count(("scan",)) < 10 else frozenset({(0x1B3B, 1, 0xFF42, b"c")})
    return fingerprint


def test_a_redetect_with_no_light_keeps_ten_tries(monkeypatch, caplog):
    eng, clock, calls = make_engine(monkeypatch, [(0, cfg), S, S])
    monkeypatch.setattr(eng, "_fingerprint", _fp_changing_after_ten_scans(calls))

    _run(eng, caplog)

    assert calls.count(("scan",)) == 20
    [line] = _lines(caplog, "re-applying")
    assert "devices changed=True" in line


def test_no_light_then_a_device_is_plugged_in(monkeypatch, caplog):
    kb = Light("kb")

    def scan(settings):
        return discovery.Scan([kb] if calls.count(("scan",)) >= 11 else [], {})
    eng, clock, calls = make_engine(monkeypatch, [(0, cfg), S, S], lights=[kb], scan=scan)
    monkeypatch.setattr(eng, "_fingerprint", _fp_changing_after_ten_scans(calls))

    _run(eng, caplog)

    assert calls.count(("scan",)) == 11
    assert calls[10:] == [("scan",), ("set_color", "kb"),      # pass 1: the device is plugged in
                          ("keepalive", "kb")]                 # pass 2: keep-alive only


RECEIVER_FP = frozenset({(catalog.RECEIVER_IDS[0], 1, 0xFF42, b"r")})


def test_no_light_then_a_wireless_child_appears(monkeypatch, caplog):
    kb = Light("kb")
    one, none = frozenset({1}), frozenset()

    def scan(settings):
        if calls.count(("scan",)) >= 11:
            return discovery.Scan([kb], {b"r": discovery.ReceiverChildren(one, one, none)})
        return discovery.Scan([], {b"r": discovery.ReceiverChildren(none, none, none)})
    eng, clock, calls = make_engine(monkeypatch, [(0, cfg), S, S, S], lights=[kb], scan=scan, fp=RECEIVER_FP)
    reads = []

    def receiver_children():
        reads.append(1)
        calls.append(("read",))
        return {b"r": none if len(reads) == 1 else one}
    monkeypatch.setattr(discovery, "receiver_children", receiver_children)

    _run(eng, caplog)

    [line] = _lines(caplog, "re-applying")
    assert "wireless changed=True" in line
    assert calls.count(("scan",)) == 11
    assert calls[10:] == [("read",),                                   # pass 1: the receiver lists none
                          ("read",), ("scan",), ("set_color", "kb"),   # pass 2: child 1 is listed
                          ("read",), ("keepalive", "kb")]              # pass 3: reads and keeps alive only


def test_no_light_and_a_pending_child(monkeypatch, caplog):
    one, none = frozenset({1}), frozenset()

    def scan(settings):
        return discovery.Scan([], {b"r": discovery.ReceiverChildren(one, none, one)})
    eng, clock, calls = make_engine(monkeypatch, [(0, cfg)] + [S] * 5, scan=scan, fp=RECEIVER_FP)
    monkeypatch.setattr(discovery, "receiver_children", lambda: {b"r": one})

    _run(eng, caplog)

    assert calls.count(("scan",)) == 10 + 3 * 10
    lines = _lines(caplog, "re-applying")
    assert len(lines) == 3
    assert all(line.startswith("re-applying (slept=False,") for line in lines)
    assert _lines(caplog, "receiver children still differ") == [
        "receiver children still differ after 3 detections; waiting for the list to change"]


def test_no_lights_left_shows_keepalive_idle(monkeypatch):
    eng, clock, calls = make_engine(monkeypatch, [])
    eng._devs = []
    eng._applied_mode = "colour"
    eng._cfg = cfg
    eng._fp = frozenset()           # what the fingerprint gives: unchanged
    eng.status["keepalive"] = "idle"

    eng._run_batch([], False)

    assert eng.status["keepalive"] == "idle"
