"""Discovery through an injected enumerator and link opener: order, filters, receiver children, hub settings."""
import json
import logging

import pytest

from leanrgbcontrol import wire_bragi as wb
from leanrgbcontrol.catalog import PRODUCTS, VENDOR_ID
from leanrgbcontrol.discovery import ReceiverChildren, find_lights, hub_setup, receiver_children, scan
from leanrgbcontrol.lights import BRAGI_TIMEOUT_MS

K100, IRONCLAW, MM800, LNP, LT100 = PRODUCTS

BRAGI_IF = {"interface_number": 1, "usage_page": 0xFF42, "usage": 1}
HUB_IF = {"interface_number": 0, "usage_page": 0xFFC0, "usage": 1}
PAD_IF = {"interface_number": 0, "usage_page": 0xFFC2, "usage": 1}


def entry(pid, path, interface):
    return {"product_id": pid, "path": path, **interface}


class FakeBus:
    """Answers `enumerate_hid(vendor_id, product_id)` from a list of entries."""

    def __init__(self, entries, *, fail_for=()):
        self.entries = entries
        self.fail_for = set(fail_for)
        self.calls = []

    def __call__(self, vendor_id, product_id):
        self.calls.append((vendor_id, product_id))
        if product_id in self.fail_for:
            raise OSError(f"enumerate failed for {product_id:04X}")
        if vendor_id != VENDOR_ID:
            return []
        return [dict(e) for e in self.entries if e["product_id"] == product_id]


class FakeReceiverLink:
    """A receiver interface: answers the children mask and each child's product id."""

    out_len = 65
    in_len = 65

    def __init__(self, children, silent, list_reply=None, read_error=None, close_error=None):
        self.children = children              # child -> product id, None (unreadable) or an exception its read raises
        self.silent = silent
        self.list_reply = list_reply          # replaces the children mask reply when given
        self.read_error = read_error          # raised by every read when given
        self.close_error = close_error        # raised by close (after marking the link closed) when given
        self.sent = []
        self.reads = []
        self.closed = False
        self._reply = b""

    def send(self, payload):
        payload = list(payload)
        self.sent.append(payload)
        target, prop = payload[0] & 0x07, payload[2]
        self._reply = b""
        if self.silent:
            return
        if target == 0 and prop == wb.PROP_CHILDREN:
            mask = sum(1 << n for n in self.children)
            self._reply = bytes([0, 2, 0, mask & 0xFF, mask >> 8]) if self.list_reply is None else self.list_reply
        elif prop == wb.PROP_PRODUCT_ID:
            pid = self.children.get(target)
            if pid is None:
                self._reply = bytes([target, 2, 5])
            elif isinstance(pid, Exception):
                self._reply = pid
            else:
                self._reply = bytes([target, 2, 0, pid & 0xFF, pid >> 8])

    def read(self, size, timeout_ms):
        self.reads.append((size, timeout_ms))
        if self.read_error is not None:
            raise self.read_error
        reply, self._reply = self._reply, b""
        if isinstance(reply, Exception):
            raise reply
        return reply

    def close(self):
        self.closed = True
        if self.close_error is not None:
            raise self.close_error


class FakeOpener:
    def __init__(self, children=None, *, silent=False, list_reply=None, read_error=None, close_error=None):
        self.children = children or {}
        self.silent = silent
        self.list_reply = list_reply
        self.read_error = read_error
        self.close_error = close_error
        self.links = []
        self.opens = []

    def __call__(self, path, *, strict_writes):
        self.opens.append((path, strict_writes))
        link = FakeReceiverLink(self.children, self.silent, self.list_reply, self.read_error, self.close_error)
        self.links.append(link)
        return link


def keys(lights):
    return [light.key for light in lights]


DESK = [
    entry(0x0C23, b"lt100", HUB_IF),
    entry(0x0C0B, b"lnp", HUB_IF),
    entry(0x1B3B, b"pad", PAD_IF),
    entry(0x1BA6, b"receiver", BRAGI_IF),
    entry(0x1B4C, b"mouse", BRAGI_IF),
    entry(0x1BAB, b"kb", BRAGI_IF),
]


def test_order_matches_window_rows():
    lights = find_lights({}, enumerate_hid=FakeBus(DESK), open_link=FakeOpener({2: 0x1B66}))
    # the cabled Ironclaw hides the child; a receiver K100 child would not be hidden by it
    assert keys(lights) == ["k100air", "ironclaw", "mm800", "lnp", "lt100"]
    bus = [e for e in DESK if e["product_id"] != 0x1B4C]
    lights = find_lights({}, enumerate_hid=FakeBus(bus), open_link=FakeOpener({2: 0x1B66}))
    assert keys(lights) == ["k100air", "ironclaw-wl", "mm800", "lnp", "lt100"]


def test_interface_filter():
    bus = FakeBus([
        entry(0x1BAB, b"kb/if2", {"interface_number": 2, "usage_page": 0xFF42, "usage": 2}),
        entry(0x1BAB, b"kb/wrong-interface", {**BRAGI_IF, "interface_number": 2}),
        entry(0x1BAB, b"kb/wrong-usage", {**BRAGI_IF, "usage": 2}),
        entry(0x1BAB, b"kb/wrong-page", {**BRAGI_IF, "usage_page": 0xFF43}),
        entry(0x1BAB, b"kb/if1", BRAGI_IF),
        entry(0x0C0B, b"lnp/wrong-page", {**HUB_IF, "usage_page": 0x0001}),
        entry(0x1B3B, b"pad/wrong-page", {**PAD_IF, "usage_page": 0x0001}),
    ])
    lights = find_lights({}, enumerate_hid=bus, open_link=FakeOpener())
    assert keys(lights) == ["k100air"]
    assert lights[0]._path == b"kb/if1"


def test_other_vendor_is_not_detected():
    bus = FakeBus([entry(0x1BAB, b"kb", BRAGI_IF)])
    assert keys(find_lights({}, enumerate_hid=bus, open_link=FakeOpener())) == ["k100air"]
    assert {vendor for vendor, _ in bus.calls} == {VENDOR_ID}


def test_cable_beats_receiver():
    bus = FakeBus([entry(0x1B4C, b"mouse", BRAGI_IF), entry(0x1BA6, b"receiver", BRAGI_IF)])
    opener = FakeOpener({1: 0x1BAB, 2: 0x2B32, 3: 0x1B66})
    lights = find_lights({}, enumerate_hid=bus, open_link=opener)
    assert keys(lights) == ["ironclaw", "k100air-wl"]
    assert lights[1]._target == 1
    assert opener.opens == [(b"receiver", False)]
    link = opener.links[0]
    assert link.sent == [wb.read_property(0, wb.PROP_CHILDREN)] + [
        wb.read_property(n, wb.PROP_PRODUCT_ID) for n in (1, 2, 3)]
    assert link.reads == [(64, 500)] * 4
    assert link.closed


def test_cable_detection_ignores_wireless_only_ids():
    bus = FakeBus([entry(0x1B66, b"m1", BRAGI_IF), entry(0x2B32, b"m2", BRAGI_IF)])
    assert find_lights({}, enumerate_hid=bus, open_link=FakeOpener()) == []


def test_unknown_and_unreadable_children_are_skipped_with_warning(caplog):
    bus = FakeBus([entry(0x1BA6, b"receiver", BRAGI_IF)])
    opener = FakeOpener({1: 0x9999, 2: None, 3: 0x1B66})
    with caplog.at_level(logging.WARNING):
        lights = find_lights({}, enumerate_hid=bus, open_link=opener)
    assert keys(lights) == ["ironclaw-wl"]
    assert lights[0]._target == 3
    warnings = [r.getMessage() for r in caplog.records if r.levelno == logging.WARNING]
    assert warnings == [
        "Receiver child 1 has an unknown product id (9999); skipped",
        "Receiver child 2 has an unknown product id (unreadable); skipped",
    ]
    assert opener.links[0].closed


def test_silent_receiver_does_not_raise():
    bus = FakeBus([entry(0x1BA6, b"receiver", BRAGI_IF), entry(0x0C0B, b"lnp", HUB_IF)])
    opener = FakeOpener({1: 0x1BAB}, silent=True)
    lights = find_lights({}, enumerate_hid=bus, open_link=opener)
    assert keys(lights) == ["lnp"]
    assert opener.links[0].sent == [wb.read_property(0, wb.PROP_CHILDREN)]
    assert opener.links[0].closed


def test_failing_receiver_open_does_not_hide_others(caplog):
    def opener(path, *, strict_writes):
        raise OSError("open failed")

    bus = FakeBus([entry(0x1BA6, b"receiver", BRAGI_IF), entry(0x1BAB, b"kb", BRAGI_IF)])
    with caplog.at_level(logging.WARNING):
        lights = find_lights({}, enumerate_hid=bus, open_link=opener)
    assert keys(lights) == ["k100air"]
    [record] = [r for r in caplog.records if "open failed" in r.getMessage()]
    assert record.levelno == logging.WARNING and record.exc_info is not None


def test_one_failing_product_does_not_hide_others(caplog):
    with caplog.at_level(logging.WARNING):
        lights = find_lights({}, enumerate_hid=FakeBus(DESK, fail_for={0x1B3B}), open_link=FakeOpener())
    assert keys(lights) == ["k100air", "ironclaw", "lnp", "lt100"]
    [record] = [r for r in caplog.records if "1B3B" in r.getMessage()]
    assert record.levelno == logging.WARNING
    assert record.exc_info is not None and isinstance(record.exc_info[1], OSError)


def test_failing_receiver_enumeration_is_logged_with_traceback(caplog):
    with caplog.at_level(logging.WARNING):
        lights = find_lights({}, enumerate_hid=FakeBus(DESK, fail_for={0x1BA6}), open_link=FakeOpener())
    assert keys(lights) == ["k100air", "ironclaw", "mm800", "lnp", "lt100"]
    [record] = [r for r in caplog.records if "1BA6" in r.getMessage()]
    assert record.levelno == logging.WARNING and record.exc_info is not None


def test_two_identical_hubs_are_both_returned():
    bus = FakeBus([entry(0x0C0B, b"lnp1", HUB_IF), entry(0x0C0B, b"lnp2", HUB_IF)])
    lights = find_lights({}, enumerate_hid=bus, open_link=FakeOpener())
    assert keys(lights) == ["lnp", "lnp"]
    assert [light._path for light in lights] == [b"lnp1", b"lnp2"]


def test_detection_opens_only_the_receiver():
    opener = FakeOpener()
    find_lights({}, enumerate_hid=FakeBus(DESK), open_link=opener)
    assert [path for path, _ in opener.opens] == [b"receiver"]


def test_hub_setup_defaults():
    assert hub_setup(LNP, {}) == ([120, 120], 1.0)
    assert hub_setup(LT100, {}) == ([108], 0.5)


def test_hub_setup_single_number_and_clamping():
    assert hub_setup(LNP, {"lighting_node_pro_leds": 60}) == ([60, 60], 1.0)
    assert hub_setup(LNP, {"lighting_node_pro_leds": [0, 250]}) == ([0, 204], 1.0)
    assert hub_setup(LNP, {"lighting_node_pro_leds": [60]}) == ([60], 1.0)
    assert hub_setup(LT100, {"lt100_leds": 300}) == ([204], 0.5)
    assert hub_setup(LT100, {"lt100_brightness": 2}) == ([108], 1.0)
    assert hub_setup(LT100, {"lt100_brightness": -1}) == ([108], 0.0)


def test_hub_setup_lt100_leds_is_one_number(caplog):
    for value in ([50, 50], [50]):
        caplog.clear()
        with caplog.at_level(logging.WARNING):
            assert hub_setup(LT100, {"lt100_leds": value}) == ([108], 0.5)
        assert [r.levelno for r in caplog.records] == [logging.WARNING], value
    caplog.clear()
    with caplog.at_level(logging.WARNING):
        assert hub_setup(LT100, {"lt100_leds": 27}) == ([27], 0.5)
    assert caplog.records == []


def test_hub_setup_malformed_values_fall_back(caplog):
    infinite = json.loads('{"single": 1e999, "listed": [60, Infinity]}')
    for value in ("abc", None, [], [60, "x"], infinite["single"], infinite["listed"], True, [60, False]):
        caplog.clear()
        with caplog.at_level(logging.WARNING):
            assert hub_setup(LNP, {"lighting_node_pro_leds": value}) == ([120, 120], 1.0)
        assert [r.levelno for r in caplog.records] == [logging.WARNING], value
    nan = json.loads('{"lt100_brightness": NaN}')["lt100_brightness"]
    for value in ("x", nan, "nan", True, False):
        caplog.clear()
        with caplog.at_level(logging.WARNING):
            assert hub_setup(LT100, {"lt100_brightness": value}) == ([108], 0.5)
        assert [r.levelno for r in caplog.records] == [logging.WARNING], value


def test_empty_world_returns_empty_list():
    opener = FakeOpener()
    assert find_lights({}, enumerate_hid=FakeBus([]), open_link=opener) == []
    assert opener.opens == []


RECEIVER = entry(0x1BA6, b"receiver", BRAGI_IF)
UNREAD = ReceiverChildren(listed=None, accounted=frozenset(), pending=frozenset())


def warnings_of(caplog):
    return [(r.levelno, r.getMessage()) for r in caplog.records if r.levelno >= logging.WARNING]


def test_scan_returns_the_same_lights_as_find_lights():
    found = find_lights({}, enumerate_hid=FakeBus(DESK), open_link=FakeOpener({2: 0x1B66}))
    result = scan({}, enumerate_hid=FakeBus(DESK), open_link=FakeOpener({2: 0x1B66}))
    assert keys(result.lights) == keys(found) == ["k100air", "ironclaw", "mm800", "lnp", "lt100"]


def test_scan_reports_children_per_receiver(caplog):
    world = [entry(0x1B4C, b"mouse", BRAGI_IF), RECEIVER]
    children = {1: 0x1BAB, 2: 0x1B66, 3: 0x9999, 4: None}
    with caplog.at_level(logging.WARNING):
        before = find_lights({}, enumerate_hid=FakeBus(world), open_link=FakeOpener(children))
    logged_before = warnings_of(caplog)
    caplog.clear()
    with caplog.at_level(logging.WARNING):
        result = scan({}, enumerate_hid=FakeBus(world), open_link=FakeOpener(children))
    assert keys(result.lights) == keys(before) == ["ironclaw", "k100air-wl"]
    assert result.receivers == {b"receiver": ReceiverChildren(
        listed=frozenset({1, 2, 3, 4}), accounted=frozenset({1, 2, 3}), pending=frozenset({4}))}
    assert warnings_of(caplog) == logged_before
    assert len(logged_before) == 2


def test_scan_reports_an_unreadable_list():
    result = scan({}, enumerate_hid=FakeBus([RECEIVER]), open_link=FakeOpener({1: 0x1BAB}, silent=True))
    assert result.lights == []
    assert result.receivers == {b"receiver": UNREAD}


def test_scan_reports_an_empty_list_as_known():
    result = scan({}, enumerate_hid=FakeBus([RECEIVER]), open_link=FakeOpener({}))
    assert result.receivers[b"receiver"].listed == frozenset()
    assert result.receivers[b"receiver"].listed is not None
    assert result.receivers == {b"receiver": ReceiverChildren(frozenset(), frozenset(), frozenset())}


def test_scan_reports_a_receiver_that_cannot_be_opened(caplog):
    def opener(path, *, strict_writes):
        raise OSError("open failed")

    bus = FakeBus([RECEIVER, entry(0x1BAB, b"kb", BRAGI_IF), entry(0x0C0B, b"lnp", HUB_IF)])
    with caplog.at_level(logging.WARNING):
        result = scan({}, enumerate_hid=bus, open_link=opener)
    assert keys(result.lights) == ["k100air", "lnp"]
    assert result.receivers == {b"receiver": UNREAD}
    [record] = [r for r in caplog.records if "open failed" in r.getMessage()]
    assert record.levelno == logging.WARNING and record.exc_info is not None


def test_scan_reports_every_listed_child_pending_when_a_child_read_raises(caplog):
    bus = FakeBus([RECEIVER, entry(0x1BAB, b"kb", BRAGI_IF), entry(0x0C0B, b"lnp", HUB_IF)])
    children = {1: 0x1B66, 2: OSError("child read failed")}
    with caplog.at_level(logging.WARNING):
        before = find_lights({}, enumerate_hid=bus, open_link=FakeOpener(children))
    logged_before = warnings_of(caplog)
    caplog.clear()
    opener = FakeOpener(children)
    with caplog.at_level(logging.WARNING):
        result = scan({}, enumerate_hid=bus, open_link=opener)
    assert keys(result.lights) == keys(before) == ["k100air", "lnp"]
    assert result.receivers == {b"receiver": ReceiverChildren(
        listed=frozenset({1, 2}), accounted=frozenset(), pending=frozenset({1, 2}))}
    assert warnings_of(caplog) == logged_before
    assert logged_before == [(logging.WARNING, "Reading receiver 1BA6 children failed: child read failed")]
    assert opener.links[0].sent == [wb.read_property(0, wb.PROP_CHILDREN)] + [
        wb.read_property(n, wb.PROP_PRODUCT_ID) for n in (1, 2)]
    assert opener.links[0].closed


def test_scan_reports_every_listed_child_pending_when_close_raises(caplog):
    bus = FakeBus([RECEIVER, entry(0x0C0B, b"lnp", HUB_IF)])
    opener = FakeOpener({1: 0x1B66, 2: 0x9999, 3: None}, close_error=OSError("close failed"))
    with caplog.at_level(logging.WARNING):
        result = scan({}, enumerate_hid=bus, open_link=opener)
    assert keys(result.lights) == ["lnp"]
    assert result.receivers == {b"receiver": ReceiverChildren(
        listed=frozenset({1, 2, 3}), accounted=frozenset(), pending=frozenset({1, 2, 3}))}
    assert "Reading receiver 1BA6 children failed: close failed" in [m for _, m in warnings_of(caplog)]


@pytest.mark.parametrize("opener", [
    FakeOpener({1: 0x1B66}, read_error=OSError("read failed")),
    FakeOpener({1: 0x1B66}, silent=True, close_error=OSError("close failed")),
], ids=["list-read-raises", "no-list-then-close-raises"])
def test_scan_reports_unreadable_when_the_list_is_not_known(opener):
    result = scan({}, enumerate_hid=FakeBus([RECEIVER]), open_link=opener)
    assert result.lights == []
    assert result.receivers == {b"receiver": UNREAD}


def test_scan_reports_nothing_for_a_receiver_that_cannot_be_enumerated():
    result = scan({}, enumerate_hid=FakeBus(DESK, fail_for={0x1BA6}), open_link=FakeOpener())
    assert result.receivers == {}


def test_scan_sends_what_find_lights_sent_before():
    children = {1: 0x1BAB, 2: 0x1B66}
    before = FakeOpener(children)
    find_lights({}, enumerate_hid=FakeBus([RECEIVER]), open_link=before)
    opener = FakeOpener(children)
    scan({}, enumerate_hid=FakeBus([RECEIVER]), open_link=opener)
    assert opener.opens == before.opens == [(b"receiver", False)]
    [link] = opener.links
    assert link.sent == before.links[0].sent == [wb.read_property(0, wb.PROP_CHILDREN)] + [
        wb.read_property(n, wb.PROP_PRODUCT_ID) for n in (1, 2)]
    assert link.reads == before.links[0].reads == [(64, 500)] * 3
    assert link.closed


def test_receiver_children_reads_only_the_list():
    opener = FakeOpener({1: 0x1BAB, 2: 0x1B66})
    assert receiver_children(enumerate_hid=FakeBus([RECEIVER]), open_link=opener) == {
        b"receiver": frozenset({1, 2})}
    assert opener.opens == [(b"receiver", False)]
    [link] = opener.links
    assert link.sent == [wb.read_property(0, wb.PROP_CHILDREN)]
    assert link.reads == [(64, BRAGI_TIMEOUT_MS)]
    assert link.closed


def test_receiver_children_none_listed():
    opener = FakeOpener({})
    assert receiver_children(enumerate_hid=FakeBus([RECEIVER]), open_link=opener) == {b"receiver": frozenset()}
    assert opener.links[0].closed


def _raising_opener(path, *, strict_writes):
    raise OSError("open failed")


@pytest.mark.parametrize("opener", [
    FakeOpener({1: 0x1BAB}, silent=True),
    FakeOpener({1: 0x1BAB}, list_reply=bytes([0, 2, 5, 0x02, 0x00])),
    FakeOpener({1: 0x1BAB}, list_reply=bytes([0, 2, 0])),
    _raising_opener,
    FakeOpener({1: 0x1BAB}, read_error=OSError("read failed")),
], ids=["no-reply", "error-status", "short-reply", "open-raises", "read-raises"])
def test_receiver_children_unreadable(opener, caplog):
    with caplog.at_level(logging.DEBUG):
        assert receiver_children(enumerate_hid=FakeBus([RECEIVER]), open_link=opener) == {b"receiver": None}
    assert warnings_of(caplog) == []
    for link in getattr(opener, "links", []):
        assert link.closed
        assert link.sent == [wb.read_property(0, wb.PROP_CHILDREN)]


def test_receiver_children_two_receivers():
    bus = FakeBus([RECEIVER, entry(0x1BA6, b"receiver-2", BRAGI_IF), entry(0x1BAB, b"kb", BRAGI_IF)])
    opener = FakeOpener({3: 0x1B66})
    assert receiver_children(enumerate_hid=bus, open_link=opener) == {
        b"receiver": frozenset({3}), b"receiver-2": frozenset({3})}
    assert [path for path, _ in opener.opens] == [b"receiver", b"receiver-2"]
    assert all(link.closed for link in opener.links)


def test_receiver_children_without_a_receiver():
    opener = FakeOpener({1: 0x1BAB})
    bus = FakeBus([entry(0x1BAB, b"kb", BRAGI_IF), entry(0x0C0B, b"lnp", HUB_IF)])
    assert receiver_children(enumerate_hid=bus, open_link=opener) == {}
    assert opener.opens == []


def test_receiver_children_when_enumeration_raises(caplog):
    opener = FakeOpener({1: 0x1BAB})
    with caplog.at_level(logging.DEBUG):
        assert receiver_children(enumerate_hid=FakeBus([RECEIVER], fail_for={0x1BA6}), open_link=opener) == {}
    assert warnings_of(caplog) == []
    assert opener.opens == []
