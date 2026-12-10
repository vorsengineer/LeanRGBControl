"""Light classes driven through a fake HID link: exact payloads, reads, opens and closes."""
import logging

import pytest

from leanrgbcontrol import hidutil
from leanrgbcontrol import k100_store as ks
from leanrgbcontrol import lights
from leanrgbcontrol import wire_bragi as wb
from leanrgbcontrol import wire_hub as wh
from leanrgbcontrol import wire_pad as wp
from leanrgbcontrol.catalog import PRODUCTS
from leanrgbcontrol.lights import BragiLight, HubLight, LightError, PadLight
from leanrgbcontrol.link import LinkError

K100, IRONCLAW, MM800, LNP, LT100 = PRODUCTS
A = (255, 32, 0)
B = (0, 77, 255)
PATH = b"sim/device"


# -- fakes ---------------------------------------------------------------------------------------

class FakeLink:
    """Records what is sent and read; each read returns the reply the device gave to the last send."""

    def __init__(self, opener, strict_writes):
        self.opener = opener
        self.strict_writes = strict_writes
        self.out_len = opener.out_len
        self.in_len = opener.in_len
        self.sent = []
        self.reads = []
        self.closes = 0
        self._reply = b""

    def send(self, payload):
        self.opener.sends += 1
        if self.opener.sends == self.opener.fail_on_send:
            raise LinkError("HID write failed: gone")
        self.sent.append(list(payload))
        self._reply = self.opener.reply(list(payload))

    def read(self, size, timeout_ms):
        self.reads.append((size, timeout_ms))
        reply, self._reply = self._reply, b""
        return reply

    def close(self):
        self.closes += 1


class FakeOpener:
    """Stands in for `open_link`: hands out FakeLinks and remembers each one."""

    def __init__(self, reply, *, out_len=65, in_len=17, fail_on_send=None):
        self.reply = reply
        self.out_len = out_len
        self.in_len = in_len
        self.fail_on_send = fail_on_send
        self.sends = 0
        self.paths = []
        self.links = []

    def __call__(self, path, *, strict_writes):
        self.paths.append(path)
        link = FakeLink(self, strict_writes)
        self.links.append(link)
        return link

    def sent(self):
        return [payload for link in self.links for payload in link.sent]

    def reads(self):
        return [read for link in self.links for read in link.reads]

    def closes(self):
        return sum(link.closes for link in self.links)


class Bragi:
    """Reply function of a modern peripheral; one mode per device ID.

    `stuck` device IDs ignore mode writes; a mode of None reads as unreadable (status 5).
    `reject_at` gives status 9 to that write packet (1 = first packet of the buffer).
    After `reply_limit` replies the device goes silent.
    """

    def __init__(self, mode=wb.MODE_HARDWARE, *, stuck=(), endpoints=(0x22, 0x01), reject_at=None,
                 reply_limit=None):
        self.modes = {}
        self.default_mode = mode
        self.stuck = set(stuck)
        self.endpoints = endpoints
        self.reject_at = reject_at
        self.reply_limit = reply_limit
        self.packet = 0
        self.replies = 0

    def __call__(self, payload):
        if self.reply_limit is not None and self.replies >= self.reply_limit:
            return b""
        self.replies += 1
        target, cmd, args = payload[0] & 0x07, payload[1], payload[2:]
        status, data = 0, []
        if cmd == wb.CMD_GET_PROPERTY:
            mode = self.modes.get(target, self.default_mode)
            if mode is None:
                status = 5
            else:
                data = [mode, 0]
        elif cmd == wb.CMD_SET_PROPERTY and args[0] == wb.PROP_MODE and target not in self.stuck:
            self.modes[target] = args[2]
        elif cmd == wb.CMD_OPEN_ENDPOINT:
            status = 0 if args[1] in self.endpoints else 3
        elif cmd in (wb.CMD_WRITE_FIRST, wb.CMD_WRITE_MORE):
            self.packet = 1 if cmd == wb.CMD_WRITE_FIRST else self.packet + 1
            status = 9 if self.packet == self.reject_at else 0
        return bytes([target, cmd, status] + data)


def hub_reply(payload):
    return bytes(16)


def silent(payload):
    return b""


# -- expected sequences, built from the wire functions ------------------------------------------

def switch_traffic(target):
    """A device found out of software mode: mode read, close handles 0 1 2, set software mode, mode read."""
    return [wb.read_property(target, wb.PROP_MODE),
            *[wb.close_handle(target, h) for h in (0, 1, 2)],
            wb.write_property(target, wb.PROP_MODE, wb.MODE_SOFTWARE),
            wb.read_property(target, wb.PROP_MODE)]


def prepare_lighting(target, brightness):
    return [wb.write_property(target, wb.PROP_BRIGHTNESS, brightness), wb.close_handle(target, 0)]


def release_bragi(target):
    return [*[wb.close_handle(target, h) for h in (0, 1, 2)],
            wb.write_property(target, wb.PROP_MODE, wb.MODE_HARDWARE)]


def keepalive_probe(target):
    return [wb.ping(target), wb.read_property(target, wb.PROP_MODE)]


def k100_apply(target, rgb, out_len):
    return [*prepare_lighting(target, 999), wb.open_endpoint(target, 0, 0x22),
            *wb.lighting_packets(target, 0, wb.per_led_frame(rgb, 137), out_len)]


def assert_each_link_closed_once(opener):
    assert [link.closes for link in opener.links] == [1] * len(opener.links)


# -- Bragi ---------------------------------------------------------------------------------------

def test_bragi_sets_colour_from_hardware_mode():
    opener = FakeOpener(Bragi(), out_len=1025)
    light = BragiLight(K100, PATH, opener)

    light.set_color(A)

    assert opener.paths == [PATH]
    assert len(opener.links) == 1
    lighting = wb.lighting_packets(0, 0, wb.per_led_frame(A, 137), 1025)
    assert len(lighting) == 1
    assert opener.sent() == [*switch_traffic(0), *prepare_lighting(0, 999),
                             wb.open_endpoint(0, 0, 0x22), *lighting]
    assert opener.sent()[-1][:12] == [0x08, 0x06, 0x00, 0x9D, 0x01, 0x00, 0x00, 0x12, 0x00, 255, 32, 0]
    assert opener.reads() == [(1024, 500)] * len(opener.sent())
    assert_each_link_closed_once(opener)


def test_bragi_skips_mode_switch_when_already_software():
    opener = FakeOpener(Bragi(mode=wb.MODE_SOFTWARE), out_len=1025)

    BragiLight(K100, PATH, opener).set_color(B)

    assert opener.sent() == [wb.read_property(0, wb.PROP_MODE), *k100_apply(0, B, 1025)]
    assert_each_link_closed_once(opener)


def test_bragi_falls_back_to_planar_endpoint():
    opener = FakeOpener(Bragi(endpoints=(0x01,)))

    BragiLight(IRONCLAW, PATH, opener).set_color(A)

    assert opener.sent() == [*switch_traffic(0), *prepare_lighting(0, 1000),
                             wb.open_endpoint(0, 0, 0x22), wb.open_endpoint(0, 0, 0x01),
                             *wb.lighting_packets(0, 0, wb.planar_frame(A, 6), 65)]
    assert opener.sent()[-1] == [0x08, 0x06, 0x00, 18, 0, 0, 0] + [255] * 6 + [32] * 6 + [0] * 6
    assert opener.reads() == [(64, 500)] * len(opener.sent())
    assert_each_link_closed_once(opener)


def test_bragi_raises_when_mode_does_not_stick():
    opener = FakeOpener(Bragi(stuck={0}), out_len=1025)

    with pytest.raises(LightError) as error:
        BragiLight(K100, PATH, opener).set_color(A)

    assert str(error.value) == "K100 RGB AIR (wired): could not enter software mode"
    assert opener.sent() == switch_traffic(0)
    assert_each_link_closed_once(opener)


def test_bragi_child_error_has_receiver_hint():
    opener = FakeOpener(Bragi(stuck={1}))

    with pytest.raises(LightError) as error:
        BragiLight(K100, PATH, opener, child=1).set_color(A)

    assert str(error.value) == ("K100 RGB AIR (Slipstream wireless): could not enter software mode"
                                " (dongle link may be stuck; re-plug the receiver or wake the device)")
    assert [link.sent for link in opener.links] == [switch_traffic(0), switch_traffic(1)]
    assert_each_link_closed_once(opener)


def test_bragi_raises_without_lighting_endpoint():
    opener = FakeOpener(Bragi(endpoints=()))

    with pytest.raises(LightError) as error:
        BragiLight(IRONCLAW, PATH, opener).set_color(A)

    assert str(error.value) == "IRONCLAW RGB WIRELESS (wired): no lighting endpoint"
    assert opener.sent() == [*switch_traffic(0), *prepare_lighting(0, 1000),
                             wb.open_endpoint(0, 0, 0x22), wb.open_endpoint(0, 0, 0x01)]
    assert_each_link_closed_once(opener)


def test_bragi_stops_streaming_on_rejected_packet():
    opener = FakeOpener(Bragi(reject_at=3))

    with pytest.raises(LightError) as error:
        BragiLight(K100, PATH, opener, child=1).set_color(A)

    assert str(error.value) == "K100 RGB AIR (Slipstream wireless): lighting write failed (status 9)"
    lighting = wb.lighting_packets(1, 0, wb.per_led_frame(A, 137), 65)
    assert len(lighting) == 7
    assert opener.links[1].sent == [*switch_traffic(1), *prepare_lighting(1, 999),
                                    wb.open_endpoint(1, 0, 0x22), *lighting[:3]]
    assert_each_link_closed_once(opener)


def test_bragi_write_without_reply_reports_status_minus_one():
    opener = FakeOpener(Bragi(mode=wb.MODE_SOFTWARE, reply_limit=4), out_len=1025)

    with pytest.raises(LightError) as error:
        BragiLight(K100, PATH, opener).set_color(A)

    assert str(error.value) == "K100 RGB AIR (wired): lighting write failed (status -1)"
    assert_each_link_closed_once(opener)


def test_bragi_keepalive_is_noop_before_first_colour():
    opener = FakeOpener(Bragi())

    BragiLight(K100, PATH, opener).keepalive()

    assert opener.links == []


def test_bragi_keepalive_pings_and_leaves_software_mode_alone():
    opener = FakeOpener(Bragi(), out_len=1025)
    light = BragiLight(K100, PATH, opener)
    light.set_color(A)
    applied = len(opener.links)

    light.keepalive()

    assert len(opener.links) == applied + 1
    assert opener.links[-1].sent == keepalive_probe(0)
    assert opener.links[-1].reads == [(1024, 500)] * 2
    assert_each_link_closed_once(opener)


def test_bragi_keepalive_reapplies_after_revert():
    device = Bragi()
    opener = FakeOpener(device, out_len=1025)
    light = BragiLight(K100, PATH, opener)
    light.set_color(A)
    device.modes[0] = wb.MODE_HARDWARE
    before = len(opener.links)

    light.keepalive()

    assert [link.sent for link in opener.links[before:]] == [
        keepalive_probe(0),
        [*switch_traffic(0), *k100_apply(0, A, 1025)],
    ]
    assert_each_link_closed_once(opener)


def test_bragi_keepalive_reapplies_when_mode_unreadable():
    device = Bragi()
    opener = FakeOpener(device, out_len=1025)
    light = BragiLight(K100, PATH, opener)
    light.set_color(A)
    device.modes[0] = None
    before = len(opener.links)

    light.keepalive()

    assert [link.sent for link in opener.links[before:]] == [
        keepalive_probe(0),
        [*switch_traffic(0), *k100_apply(0, A, 1025)],
    ]


def _keepalive_log(caplog, mode_after_apply, *, set_first=True):
    """Keep-alive a K100 whose mode is `mode_after_apply`; the records from leanrgbcontrol.lights."""
    device = Bragi()
    light = BragiLight(K100, PATH, FakeOpener(device, out_len=1025))
    if set_first:
        light.set_color(A)
        device.modes[0] = mode_after_apply
    caplog.clear()
    with caplog.at_level(logging.DEBUG, logger="leanrgbcontrol.lights"):
        light.keepalive()
    return [(r.levelno, r.getMessage()) for r in caplog.records if r.name == "leanrgbcontrol.lights"]


def test_bragi_keepalive_logs_reapply_after_revert(caplog):
    assert _keepalive_log(caplog, wb.MODE_HARDWARE) == [
        (logging.INFO, "K100 RGB AIR (wired): mode 1, re-applying colour")]


def test_bragi_keepalive_logs_reapply_when_mode_unreadable(caplog):
    assert _keepalive_log(caplog, None) == [
        (logging.INFO, "K100 RGB AIR (wired): mode None, re-applying colour")]


def test_bragi_keepalive_logs_nothing_in_software_mode(caplog):
    assert _keepalive_log(caplog, wb.MODE_SOFTWARE) == []


def test_bragi_keepalive_logs_nothing_before_first_colour(caplog):
    assert _keepalive_log(caplog, None, set_first=False) == []


def test_bragi_keepalive_after_rejected_write_in_software_mode_does_not_reapply():
    opener = FakeOpener(Bragi(reject_at=1), out_len=1025)
    light = BragiLight(K100, PATH, opener)
    with pytest.raises(LightError):
        light.set_color(A)
    before = len(opener.links)

    light.keepalive()

    assert [link.sent for link in opener.links[before:]] == [keepalive_probe(0)]


def test_bragi_failed_apply_is_retried_by_keepalive():
    device = Bragi(stuck={0})
    opener = FakeOpener(device, out_len=1025)
    light = BragiLight(K100, PATH, opener)
    with pytest.raises(LightError):
        light.set_color(A)
    device.stuck.clear()
    before = len(opener.links)

    light.keepalive()

    assert [link.sent for link in opener.links[before:]] == [
        keepalive_probe(0),
        [*switch_traffic(0), *k100_apply(0, A, 1025)],
    ]
    assert_each_link_closed_once(opener)


def test_bragi_keepalive_raises_when_reapply_fails():
    device = Bragi()
    opener = FakeOpener(device, out_len=1025)
    light = BragiLight(K100, PATH, opener)
    light.set_color(A)
    device.modes[0] = wb.MODE_HARDWARE
    device.stuck.add(0)

    with pytest.raises(LightError) as error:
        light.keepalive()

    assert str(error.value) == "K100 RGB AIR (wired): could not enter software mode"
    assert_each_link_closed_once(opener)


def test_bragi_child_puts_receiver_in_software_mode_first():
    opener = FakeOpener(Bragi())

    BragiLight(K100, PATH, opener, child=1).set_color(A)

    assert [link.sent for link in opener.links] == [
        switch_traffic(0),
        [*switch_traffic(1), *k100_apply(1, A, 65)],
    ]
    assert opener.links[1].sent[0] == [0x09, 0x02, 0x03, 0x00]
    assert opener.paths == [PATH, PATH]
    assert opener.reads() == [(64, 500)] * len(opener.sent())
    assert_each_link_closed_once(opener)


def test_bragi_child_ignores_receiver_mode_readback():
    opener = FakeOpener(Bragi(stuck={0}, endpoints=(0x01,)))

    BragiLight(IRONCLAW, PATH, opener, child=2).set_color(A)

    assert [link.sent for link in opener.links] == [
        switch_traffic(0),
        [*switch_traffic(2), *prepare_lighting(2, 1000), wb.open_endpoint(2, 0, 0x22),
         wb.open_endpoint(2, 0, 0x01), *wb.lighting_packets(2, 0, wb.planar_frame(A, 6), 65)],
    ]


def test_bragi_child_keepalive_pings_child_then_reapplies_through_receiver():
    device = Bragi()
    opener = FakeOpener(device)
    light = BragiLight(K100, PATH, opener, child=1)
    light.set_color(A)
    device.modes[1] = wb.MODE_HARDWARE
    before = len(opener.links)

    light.keepalive()

    assert [link.sent for link in opener.links[before:]] == [
        keepalive_probe(1),
        [wb.read_property(0, wb.PROP_MODE)],
        [*switch_traffic(1), *k100_apply(1, A, 65)],
    ]
    assert_each_link_closed_once(opener)


def test_bragi_release():
    opener = FakeOpener(Bragi(), out_len=1025)

    BragiLight(K100, PATH, opener).release()

    assert opener.sent() == release_bragi(0)
    assert opener.sent()[-1] == [0x08, 0x01, 0x03, 0x00, 0x01, 0x00, 0x00]
    assert opener.reads() == [(1024, 500)] * 4
    assert_each_link_closed_once(opener)


def test_bragi_child_release_touches_only_the_child():
    opener = FakeOpener(Bragi())

    BragiLight(IRONCLAW, PATH, opener, child=5).release()

    assert opener.sent() == release_bragi(5)
    assert_each_link_closed_once(opener)


def test_bragi_close_holds_nothing():
    opener = FakeOpener(Bragi())

    BragiLight(K100, PATH, opener).close()

    assert opener.links == []


def test_bragi_uses_lenient_links():
    opener = FakeOpener(Bragi())
    light = BragiLight(K100, PATH, opener, child=1)
    light.set_color(A)
    light.keepalive()
    light.release()

    assert [link.strict_writes for link in opener.links] == [False] * 4


# -- hub -----------------------------------------------------------------------------------------

def test_hub_set_colour_and_commit_once():
    opener = FakeOpener(hub_reply)

    HubLight(LNP, PATH, opener, leds=[120, 120], scale=1.0).set_color(A)

    channel_0 = wh.channel_packets(0, 120, A)
    channel_1 = wh.channel_packets(1, 120, A)
    assert len(channel_0) == len(channel_1) == 11
    assert opener.sent() == [*channel_0, *channel_1, wh.commit()]
    assert opener.sent()[-1] == [0x33, 0xFF]
    assert opener.reads() == [(17, 100)] * 23
    assert len(opener.links) == 1
    assert opener.closes() == 0


def test_hub_applies_output_scale():
    opener = FakeOpener(hub_reply)

    HubLight(LT100, PATH, opener, leds=[108], scale=0.5).set_color(A)

    assert opener.sent() == [*wh.channel_packets(0, 108, (127, 16, 0)), wh.commit()]
    assert opener.sent()[2:5] == [[0x32, 0, 0, 50, 0] + [127] * 50,
                                  [0x32, 0, 0, 50, 1] + [16] * 50,
                                  [0x32, 0, 0, 50, 2] + [0] * 50]


def test_hub_skips_empty_channel_but_releases_it():
    opener = FakeOpener(hub_reply)
    light = HubLight(LNP, PATH, opener, leds=[0, 60], scale=1.0)

    light.set_color(A)
    assert opener.sent() == [*wh.channel_packets(1, 60, A), wh.commit()]
    applied = len(opener.sent())

    light.release()
    assert opener.sent()[applied:] == [[0x38, 0, 0x01], [0x38, 1, 0x01]]
    assert len(opener.links) == 1
    assert opener.closes() == 1


def test_hub_keeps_link_open_and_keepalive_commits():
    opener = FakeOpener(hub_reply)
    light = HubLight(LNP, PATH, opener, leds=[120, 120], scale=1.0)
    light.set_color(A)
    applied = len(opener.sent())

    light.keepalive()
    light.set_color(B)

    assert len(opener.links) == 1
    assert opener.closes() == 0
    assert opener.sent()[applied] == wh.commit()
    assert opener.reads()[applied] == (17, 100)
    assert opener.sent()[applied + 1:] == [*wh.channel_packets(0, 120, B), *wh.channel_packets(1, 120, B),
                                           wh.commit()]


def test_hub_keepalive_before_first_colour_opens_and_commits():
    opener = FakeOpener(hub_reply)

    HubLight(LT100, PATH, opener, leds=[108], scale=0.5).keepalive()

    assert opener.sent() == [wh.commit()]
    assert len(opener.links) == 1


def test_hub_no_reply_to_commit_raises():
    opener = FakeOpener(silent)
    light = HubLight(LNP, PATH, opener, leds=[120, 120], scale=1.0)

    with pytest.raises(LightError) as error:
        light.set_color(A)
    assert str(error.value) == "Lighting Node PRO: no reply to commit"
    assert opener.sent()[-1] == wh.commit()
    assert opener.closes() == 0

    with pytest.raises(LightError) as error:
        light.keepalive()
    assert str(error.value) == "Lighting Node PRO: no reply to commit"
    assert len(opener.links) == 1

    light.close()
    assert opener.closes() == 1


def test_hub_close_then_keepalive_reopens():
    opener = FakeOpener(hub_reply)
    light = HubLight(LNP, PATH, opener, leds=[120, 120], scale=1.0)
    light.set_color(A)

    light.close()
    assert opener.closes() == 1
    light.close()
    assert opener.closes() == 1

    light.keepalive()
    assert len(opener.links) == 2
    assert opener.links[1].sent == [wh.commit()]
    assert opener.links[1].closes == 0

    light.release()
    assert len(opener.links) == 2
    assert opener.links[1].sent[1:] == [wh.channel_mode(0, False), wh.channel_mode(1, False)]
    assert opener.links[1].closes == 1


def test_hub_release_opens_when_needed_and_closes_even_when_write_fails():
    opener = FakeOpener(hub_reply, fail_on_send=1)
    light = HubLight(LT100, PATH, opener, leds=[108], scale=0.5)

    with pytest.raises(LinkError):
        light.release()

    assert len(opener.links) == 1
    assert opener.closes() == 1


def test_hub_uses_strict_links():
    opener = FakeOpener(hub_reply)
    light = HubLight(LNP, PATH, opener, leds=[120, 120], scale=1.0)
    light.set_color(A)
    light.close()
    light.keepalive()

    assert opener.paths == [PATH, PATH]
    assert [link.strict_writes for link in opener.links] == [True, True]


def test_hub_store_two_channels():
    opener = FakeOpener(hub_reply)

    HubLight(LNP, PATH, opener, leds=[120, 120], scale=1.0).store((0, 255, 0))

    # confirmed on hardware: Lighting Node PRO, 120 LEDs on both channels, green at full brightness
    def channel(ch):
        return [[0x37, ch], [0x34, ch], [0x38, ch, 0x01],
                [0x35, ch, 0x00, 0x78, 0x04, 0x01, 0x01, 0x00, 0x00, 0x00, 0xFF, 0x00] + [0x00] * 12,
                [0x39, ch, 0x64]]
    assert opener.sent() == [*channel(0x00), *channel(0x01), [0x33, 0xFF]]
    assert opener.reads() == [(17, 200)] * 11
    assert len(opener.links) == 1
    assert opener.links[0].strict_writes is True
    assert opener.closes() == 0


def test_hub_store_applies_the_output_scale():
    opener = FakeOpener(hub_reply)

    HubLight(LT100, PATH, opener, leds=[108], scale=0.5).store(A)

    assert opener.sent() == [*wh.store_packets(0, 108, wh.EFFECT_STATIC, (127, 16, 0)), wh.commit()]
    assert opener.sent()[3][9:12] == [127, 16, 0]


def test_hub_store_skips_a_channel_with_no_leds():
    opener = FakeOpener(hub_reply)

    HubLight(LNP, PATH, opener, leds=[0, 60], scale=1.0).store(A)

    assert opener.sent() == [*wh.store_packets(1, 60, wh.EFFECT_STATIC, A), wh.commit()]


def test_hub_store_with_fewer_led_counts_than_channels_stores_only_those():
    opener = FakeOpener(hub_reply)

    HubLight(LNP, PATH, opener, leds=[120], scale=1.0).store(A)

    assert opener.sent() == [*wh.store_packets(0, 120, wh.EFFECT_STATIC, A), wh.commit()]
    assert all(packet[1] == 0 for packet in opener.sent()[:-1])


def test_hub_store_ignores_extra_channels():
    opener = FakeOpener(hub_reply)

    HubLight(LNP, PATH, opener, leds=[10, 20, 30], scale=1.0).store(A)

    assert opener.sent() == [*wh.store_packets(0, 10, wh.EFFECT_STATIC, A),
                             *wh.store_packets(1, 20, wh.EFFECT_STATIC, A), wh.commit()]
    assert all(packet[1] in (0, 1) for packet in opener.sent()[:-1])


def test_hub_store_rainbow():
    opener = FakeOpener(hub_reply)

    HubLight(LNP, PATH, opener, leds=[120, 120], scale=1.0).store_rainbow()

    assert opener.sent() == [*wh.store_packets(0, 120, wh.EFFECT_RAINBOW),
                             *wh.store_packets(1, 120, wh.EFFECT_RAINBOW), wh.commit()]
    assert opener.sent()[3] == [0x35, 0, 0, 0x78, 0x00, 1, 1, 0, 0] + [0] * 15
    assert opener.reads() == [(17, 200)] * 11
    assert len(opener.links) == 1
    assert opener.closes() == 0


def test_hub_store_without_replies_is_not_an_error():
    opener = FakeOpener(silent)
    light = HubLight(LNP, PATH, opener, leds=[120, 120], scale=1.0)

    light.store(A)
    light.store_rainbow()

    assert len(opener.sent()) == 22
    assert opener.sent()[-1] == wh.commit()
    assert opener.reads() == [(17, 200)] * 22


def test_hub_store_failed_write_raises_and_keeps_the_link():
    opener = FakeOpener(hub_reply, fail_on_send=4)
    light = HubLight(LNP, PATH, opener, leds=[120, 120], scale=1.0)

    with pytest.raises(LinkError, match="HID write failed: gone"):
        light.store(A)

    assert opener.sent() == wh.store_packets(0, 120, wh.EFFECT_STATIC, A)[:3]
    assert len(opener.links) == 1
    assert opener.closes() == 0


def test_hub_set_colour_after_store_is_unchanged():
    fresh = FakeOpener(hub_reply)
    HubLight(LNP, PATH, fresh, leds=[120, 120], scale=1.0).set_color(B)
    opener = FakeOpener(hub_reply)
    light = HubLight(LNP, PATH, opener, leds=[120, 120], scale=1.0)
    light.store(A)
    stored = len(opener.sent())

    light.set_color(B)

    assert opener.sent()[stored:] == fresh.sent()
    assert opener.reads()[stored:] == fresh.reads()
    assert len(opener.links) == 1


# -- MM800 ---------------------------------------------------------------------------------------

def test_pad_set_colour():
    opener = FakeOpener(silent)

    PadLight(MM800, PATH, opener).set_color(A)

    assert opener.sent() == [[0x07, 0x05, 0x02, 0x00, 0x01], [0x07, 0x04, 0x02, 0x00, 0x00],
                             [0x07, 0x22, 0x14, 0x00] + list(A) * 15]
    assert opener.reads() == [(17, 50)] * 3
    assert len(opener.links) == 1
    assert_each_link_closed_once(opener)
    assert opener.links[0].strict_writes is True


def test_pad_release():
    opener = FakeOpener(silent)

    PadLight(MM800, PATH, opener).release()

    assert opener.sent() == wp.hand_back()
    assert opener.reads() == [(17, 50)] * 2
    assert_each_link_closed_once(opener)
    assert opener.links[0].strict_writes is True


def test_pad_keepalive_does_nothing():
    opener = FakeOpener(silent)
    light = PadLight(MM800, PATH, opener)

    light.keepalive()
    light.close()

    assert light.needs_keepalive is False
    assert opener.links == []


def test_pad_closes_link_when_write_fails():
    opener = FakeOpener(silent, fail_on_send=1)

    with pytest.raises(LinkError):
        PadLight(MM800, PATH, opener).set_color(A)

    assert opener.sent() == []
    assert_each_link_closed_once(opener)


# -- shared --------------------------------------------------------------------------------------

def test_light_attributes():
    opener = FakeOpener(silent)
    cable = BragiLight(K100, PATH, opener)
    child = BragiLight(IRONCLAW, PATH, opener, child=2)
    lnp = HubLight(LNP, PATH, opener, leds=[120, 120], scale=1.0)
    lt100 = HubLight(LT100, PATH, opener, leds=[108], scale=0.5)
    pad = PadLight(MM800, PATH, opener)

    def strings(light):
        return light.key, light.label, light.subtitle, light.name, light.needs_keepalive

    assert strings(cable) == ("k100air", "K100 RGB AIR", "Keyboard · USB", "K100 RGB AIR (wired)", True)
    assert strings(child) == ("ironclaw-wl", "IRONCLAW RGB WIRELESS", "Mouse · Wireless",
                              "IRONCLAW RGB WIRELESS (Slipstream wireless)", True)
    assert strings(lnp) == ("lnp", "Lighting Node PRO", "Controller · 2 channels", "Lighting Node PRO", True)
    assert strings(lt100) == ("lt100", "iCUE LT100 Smart Lighting Tower", "Controller · 1 channel",
                              "iCUE LT100 Smart Lighting Tower", True)
    assert strings(pad) == ("mm800", "MM800 RGB POLARIS", "Mousepad · USB", "MM800 RGB POLARIS", False)
    assert opener.links == []


def test_can_store_per_light_class():
    opener = FakeOpener(silent)

    assert HubLight(LNP, PATH, opener, leds=[120, 120], scale=1.0).can_store is True
    assert HubLight(LT100, PATH, opener, leds=[108], scale=0.5).can_store is True
    assert BragiLight(K100, PATH, opener).can_store is True
    assert BragiLight(K100, PATH, opener).store_needs_cable is False
    for child in range(1, 8):
        assert BragiLight(K100, PATH, opener, child=child).can_store is False
        assert BragiLight(K100, PATH, opener, child=child).store_needs_cable is True
    assert BragiLight(IRONCLAW, PATH, opener).can_store is False
    assert BragiLight(IRONCLAW, PATH, opener).store_needs_cable is False
    assert BragiLight(IRONCLAW, PATH, opener, child=2).can_store is False
    assert BragiLight(IRONCLAW, PATH, opener, child=2).store_needs_cable is False
    assert HubLight(LNP, PATH, opener, leds=[120, 120], scale=1.0).store_needs_cable is False
    assert HubLight(LT100, PATH, opener, leds=[108], scale=0.5).store_needs_cable is False
    assert PadLight(MM800, PATH, opener).can_store is False
    assert PadLight(MM800, PATH, opener).store_needs_cable is False
    assert opener.links == []


def test_no_other_light_has_a_store_effect_method():
    assert not hasattr(HubLight, "store_effect")
    assert not hasattr(PadLight, "store_effect")


# -- K100 store ----------------------------------------------------------------------------------

class RunEffectStub:
    """Stands in for `k100_store.run_effect`: records its call and returns `result` (or raises `error`)."""

    def __init__(self, result=None, error=None):
        self.result = result
        self.error = error
        self.calls = []

    def __call__(self, path, **kwargs):
        self.calls.append((path, kwargs))
        if self.error is not None:
            raise self.error
        return self.result


def test_store_effect_passes_through(monkeypatch, tmp_path):
    result = ks.StoreResult(intent=ks.INTENT_STATIC, verdict=ks.STORED, written=True, first_sent=True)
    stub = RunEffectStub(result)
    monkeypatch.setattr(lights, "run_effect", stub)
    opener = FakeOpener(Bragi())
    store_opener = object()
    should_stop = lambda: False      # noqa: E731
    note = lambda: None              # noqa: E731
    light = BragiLight(K100, PATH, opener, store_opener=store_opener)

    got = light.store_effect(ks.INTENT_STATIC, rgb=(1, 2, 3), replace_sha256="ab" * 32,
                             copy_folder=tmp_path, should_stop=should_stop, note=note)

    assert got is result
    assert stub.calls == [(PATH, {"intent": ks.INTENT_STATIC, "rgb": (1, 2, 3), "replace_sha256": "ab" * 32,
                                  "copy_folder": tmp_path, "should_stop": should_stop, "note": note,
                                  "opener": store_opener})]
    assert opener.links == []


def test_store_effect_defaults(monkeypatch, tmp_path):
    stub = RunEffectStub(ks.StoreResult(intent=ks.INTENT_READ, verdict=ks.READ))
    monkeypatch.setattr(lights, "run_effect", stub)

    BragiLight(K100, PATH, FakeOpener(Bragi())).store_effect(ks.INTENT_READ, copy_folder=tmp_path)

    (path, kwargs), = stub.calls
    assert path == PATH
    assert kwargs["intent"] == ks.INTENT_READ
    assert kwargs["rgb"] is None and kwargs["replace_sha256"] is None
    assert kwargs["opener"] is ks.open_effect_device
    assert kwargs["should_stop"]() is False
    assert kwargs["note"]() is None


def test_store_effect_raising_counts_as_written(monkeypatch, tmp_path):
    monkeypatch.setattr(lights, "run_effect", RunEffectStub(error=RuntimeError("boom")))

    got = BragiLight(K100, PATH, FakeOpener(Bragi())).store_effect(ks.INTENT_FACTORY, copy_folder=tmp_path)

    assert got == ks.StoreResult(intent=ks.INTENT_FACTORY, verdict=ks.NOT_VERIFIED, written=True,
                                 found="unknown", reason="internal error", first_sent=True)


@pytest.mark.parametrize("product, child", [(K100, 1), (K100, 7), (IRONCLAW, 0), (IRONCLAW, 2)])
def test_store_effect_refused_on_a_child(monkeypatch, tmp_path, product, child):
    stub = RunEffectStub(ks.StoreResult(intent=ks.INTENT_READ, verdict=ks.READ))
    monkeypatch.setattr(lights, "run_effect", stub)
    opener = FakeOpener(Bragi())
    light = BragiLight(product, PATH, opener, child=child)

    for intent in (ks.INTENT_READ, ks.INTENT_STATIC, ks.INTENT_FACTORY):
        with pytest.raises(ValueError):
            light.store_effect(intent, rgb=(1, 2, 3), copy_folder=tmp_path)

    assert stub.calls == []
    assert opener.links == []


def test_the_store_opener_is_looked_up_at_call_time(monkeypatch, tmp_path):
    light = BragiLight(K100, PATH, FakeOpener(Bragi()))
    calls = []

    class Device:
        def close(self):
            calls.append("close")

    def report_lengths(path):
        calls.append(("report_lengths", path))
        return 65, 65

    def open_path(path):
        calls.append(("open_path", path))
        return Device()

    monkeypatch.setattr(hidutil, "report_lengths", report_lengths)
    monkeypatch.setattr(hidutil, "open_path", open_path)

    got = light.store_effect(ks.INTENT_READ, copy_folder=tmp_path)

    assert calls == [("report_lengths", PATH), ("open_path", PATH), "close"]
    assert (got.verdict, got.reason, got.written, got.first_sent) == (
        ks.REFUSED, "this keyboard's USB connection is not the one this app knows", False, False)


def test_device_gone_mid_operation_raises_and_closes():
    hub_opener = FakeOpener(hub_reply, fail_on_send=3)
    hub_light = HubLight(LNP, PATH, hub_opener, leds=[120, 120], scale=1.0)
    with pytest.raises(LinkError, match="HID write failed: gone"):
        hub_light.set_color(A)
    assert len(hub_opener.sent()) == 2
    assert hub_opener.closes() == 0           # the hub keeps its link after a failed set_color
    hub_light.keepalive()
    assert len(hub_opener.links) == 1
    hub_light.release()
    assert hub_opener.closes() == 1

    bragi_opener = FakeOpener(Bragi(reply_limit=2), out_len=1025)
    with pytest.raises(LightError, match="could not enter software mode"):
        BragiLight(K100, PATH, bragi_opener).set_color(A)
    assert bragi_opener.sent() == switch_traffic(0)
    assert_each_link_closed_once(bragi_opener)
