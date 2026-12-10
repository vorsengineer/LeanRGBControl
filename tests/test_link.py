"""HidLink: report-id prefix, padding, size check, write-failure policy, debug packet log,
and the fixed rule that keeps normal code off stored files."""
import json
import logging
from pathlib import Path

import pytest

from leanrgbcontrol import hidutil
from leanrgbcontrol import wire_bragi
from leanrgbcontrol import wire_hub
from leanrgbcontrol import wire_pad
from leanrgbcontrol.link import HidLink, LinkError, open_link

PATH = b"\\\\?\\hid#fake"
RECORDINGS = Path(__file__).parent / "golden" / "recordings"


class FakeDevice:
    def __init__(self, write_result=None, reply=(0x00, 0x12, 0x00)):
        self.writes = []
        self.read_args = []
        self.reply = list(reply)
        self.closed = False
        self._write_result = write_result

    def write(self, data):
        self.writes.append(bytes(data))
        return len(data) if self._write_result is None else self._write_result

    def read(self, size, timeout_ms):
        self.read_args.append((size, timeout_ms))
        return list(self.reply)

    def error(self):
        return "boom"

    def close(self):
        self.closed = True


def _install(monkeypatch, device, lengths):
    monkeypatch.setattr(hidutil, "report_lengths", lambda path: lengths)
    monkeypatch.setattr(hidutil, "open_path", lambda path: device)


@pytest.fixture
def dev():
    return FakeDevice()


@pytest.fixture
def link(monkeypatch, dev):
    _install(monkeypatch, dev, (17, 65))
    return open_link(PATH, strict_writes=True)


@pytest.fixture
def failing_dev():
    return FakeDevice(write_result=-1)


@pytest.fixture
def strict(monkeypatch, failing_dev):
    _install(monkeypatch, failing_dev, (17, 65))
    return open_link(PATH, strict_writes=True)


@pytest.fixture
def lenient(monkeypatch, failing_dev):
    _install(monkeypatch, failing_dev, (17, 65))
    return open_link(PATH, strict_writes=False)


def test_send_pads_to_report_length_with_report_id(link, dev):
    link.send([0x33, 0xFF])
    assert dev.writes == [bytes([0x00, 0x33, 0xFF]) + bytes(62)]


def test_unknown_report_lengths_fall_back(monkeypatch, dev):
    _install(monkeypatch, dev, (0, 0))
    link = open_link(PATH, strict_writes=True)
    assert (link.out_len, link.in_len) == (65, 17)


def test_oversized_packet_raises_and_sends_nothing(link, dev):
    with pytest.raises(LinkError, match="packet of 66 bytes exceeds report length 65"):
        link.send([1] * 65)
    assert dev.writes == []


def test_strict_link_raises_on_failed_write(strict):
    with pytest.raises(LinkError, match="HID write failed: boom"):
        strict.send([1])


def test_lenient_link_ignores_failed_write(lenient, failing_dev):
    lenient.send([1])
    assert len(failing_dev.writes) == 1


def test_read_returns_bytes_and_passes_size_and_timeout(link, dev):
    assert link.read(16, 100) == bytes(dev.reply) and dev.read_args == [(16, 100)]


def test_close_closes_device(link, dev):
    link.close()
    assert dev.closed


def test_send_and_read_are_logged_at_debug(caplog, link, dev):
    dev.reply = [0, 1, 2]
    with caplog.at_level(logging.DEBUG, logger="leanrgbcontrol.link"):
        link.send([0x33, 0xFF])
        link.read(16, 100)
    assert caplog.messages == ["> 33 ff", "< 00 01 02"]


def test_empty_read_is_logged_as_no_reply(caplog, link, dev):
    dev.reply = []
    with caplog.at_level(logging.DEBUG, logger="leanrgbcontrol.link"):
        assert link.read(16, 100) == b""
    assert caplog.messages == ["< (no reply)"]


def test_long_packets_are_truncated_in_the_log(caplog, link):
    with caplog.at_level(logging.DEBUG, logger="leanrgbcontrol.link"):
        link.send(list(range(40)))
    assert caplog.messages == ["> " + " ".join(f"{n:02x}" for n in range(16))]


def test_nothing_is_logged_above_debug(caplog, link):
    with caplog.at_level(logging.INFO, logger="leanrgbcontrol.link"):
        link.send([0x33, 0xFF])
        link.read(16, 100)
    assert [r for r in caplog.records if r.name == "leanrgbcontrol.link"] == []


# --- The rule on the normal link: no stored file can be opened, read or written ---

def _link_with(dev, out_len):
    return HidLink(dev, in_len=out_len, out_len=out_len, strict_writes=True)


@pytest.mark.parametrize("d", range(0x08, 0x10))
@pytest.mark.parametrize("payload", [
    [0x06, 0x01, 0x88, 0, 0, 0],
    [0x06, 0x02],
    [0x07, 0x01],
    [0x06],
    [0x08, 0x01],
    [0x09, 0x01],
    [0x09, 0x00],
    [0x0D, 0x01, 0x62, 0x6D],
    [0x0D, 0x00, 0x62, 0x6D],
    [0x0D, 0x00, 0x22, 0x01],
    [0x0D, 0x00, 0x02],
    [0x0D, 0x01, 0x22],
], ids=lambda p: " ".join(f"{b:02x}" for b in p))
def test_normal_link_refuses_stored_file_forms(d, payload):
    dev = FakeDevice()
    link = _link_with(dev, 1025)
    with pytest.raises(LinkError):
        link.send([d] + payload)
    assert dev.writes == []


@pytest.mark.parametrize("d", range(0x08, 0x10))
@pytest.mark.parametrize("payload", [
    [0x06, 0x00, 0x10, 0x00, 0x0D, 0x01, 0x62, 0x6D, 0x22],     # colour data that holds 0D 01 62
    [0x06, 0x00, 0x88, 0x00, 0x00, 0x00, 0x01, 0x02, 0x03],     # 06 00 whose data begins 88 00 00 00
    [0x07, 0x00, 0x0D, 0x01, 0x62, 0x09, 0x01, 0x08, 0x01],     # a continuation holding other forms
], ids=lambda p: " ".join(f"{b:02x}" for b in p[:4]))
def test_normal_link_looks_only_at_the_command_bytes_not_the_data(d, payload):
    dev = FakeDevice()
    _link_with(dev, 1025).send([d] + payload)
    assert len(dev.writes) == 1
    assert dev.writes[0][1:len(payload) + 2] == bytes([d] + payload)


@pytest.mark.parametrize("n", [0, 1])
def test_normal_link_lets_everything_the_app_sends_pass(n):
    d = 0x08 + n
    keyboard = wire_bragi.lighting_packets(n, 0, wire_bragi.per_led_frame((1, 2, 3), 137), 1025)
    mouse = wire_bragi.lighting_packets(n, 0, [0x40] * 18, 65)
    # The keyboard's frame through the receiver's 64-byte reports needs 07 continuations.
    keyboard_wireless = wire_bragi.lighting_packets(n, 0, wire_bragi.per_led_frame((1, 2, 3), 137), 65)
    keyboard_wireless += wire_bragi.lighting_packets(n, 0, wire_bragi.per_led_frame((0, 0, 0), 137), 65)
    assert len(keyboard[0]) - 7 == 413                    # the whole 413-byte frame in one packet
    assert [p[1] for p in mouse] == [0x06]                # 18 bytes fit one 64-byte report
    assert [p[1] for p in keyboard_wireless].count(0x07) >= 6 and {p[2] for p in keyboard_wireless} == {0x00}
    small = [[d, 0x0D, 0x00, 0x22], [d, 0x0D, 0x00, 0x01], [d, 0x0D, 0x00, 0x22, 0x00]]
    small += [wire_bragi.open_endpoint(n, 0, ep) for ep in (0x22, 0x01)]
    small += [wire_bragi.close_handle(n, h) for h in (0, 1, 2)]
    small += [wire_bragi.read_property(n, prop) for prop in (0x02, 0x03, 0x12, 0x13, 0x36)]
    small += [wire_bragi.write_property(n, 0x03, mode) for mode in (1, 2)]
    small += [wire_bragi.write_property(n, 0x02, 999), wire_bragi.ping(n)]
    packets = [(p, 1025) for p in small + keyboard] + [(p, 65) for p in small + mouse + keyboard_wireless]
    for packet, out_len in packets:
        dev = FakeDevice()
        _link_with(dev, out_len).send(packet)
        assert len(dev.writes) == 1, packet
        assert dev.writes[0][1:len(packet) + 1] == bytes(packet)


def test_hub_and_pad_packets_never_start_with_08_to_0F():
    packets = []
    for channel in (0, 1):
        for software in (True, False):
            packets.append(wire_hub.channel_mode(channel, software))
        for leds in (0, 1, 50, 51, 204, 300):
            packets += wire_hub.channel_packets(channel, leds, (0x08, 0x0D, 0x0F))
            for effect in (wire_hub.EFFECT_RAINBOW, wire_hub.EFFECT_STATIC):
                packets += wire_hub.store_packets(channel, leds, effect, (0x08, 0x0D, 0x0F))
    packets.append(wire_hub.commit())
    packets += wire_pad.takeover() + wire_pad.hand_back()
    packets.append(wire_pad.zone_colours((0x08, 0x0D, 0x0F)))
    assert packets
    assert [p for p in packets if 0x08 <= p[0] <= 0x0F] == []


def _recorded_writes(paths):
    """Every packet the app wrote in the given golden recordings, as (scenario, out_len, payload)."""
    writes = []
    for path in paths:
        recording = json.loads(path.read_text(encoding="utf-8"))
        for step in recording["steps"]:
            if step["step"][0] == "store_effect":
                continue        # sent by the store session on its own device, not through the normal link
            for event in step["io"]:
                if event["op"] == "write":
                    report = bytes.fromhex(event["hex"])          # trailing zeros were cut when recorded
                    report += bytes(event["len"] - len(report))
                    writes.append((path.stem, event["len"], report[1:]))
    return writes


def test_normal_link_lets_every_recorded_packet_pass():
    paths = sorted(RECORDINGS.glob("*.json"))
    writes = _recorded_writes(paths)
    bragi = [payload for _, _, payload in writes if 0x08 <= payload[0] <= 0x0F]
    assert len(paths) >= 37
    assert len(bragi) > 500 and {p[1] for p in bragi} >= {0x01, 0x02, 0x05, 0x06, 0x07, 0x0D, 0x12}
    refused = []
    for name, out_len, payload in writes:
        dev = FakeDevice()
        try:
            _link_with(dev, out_len).send(payload)
        except LinkError:
            refused.append((name, payload.rstrip(b"\0").hex()))
        else:
            assert len(dev.writes) == 1
    assert refused == []


def test_normal_link_refuses_the_stored_file_packets_of_the_store_recording():
    recording = json.loads((RECORDINGS / "k100air_store.json").read_text(encoding="utf-8"))
    [step] = [step for step in recording["steps"] if step["step"][0] == "store_effect"]
    forms = {"open on handle 1": [], "length": [], "read": [], "write": []}
    for event in step["io"]:
        if event["op"] != "write":
            continue
        report = bytes.fromhex(event["hex"])
        payload = (report + bytes(event["len"] - len(report)))[1:]
        if payload[1] == 0x0D and payload[2] == 0x01:
            forms["open on handle 1"].append((event["len"], payload))
        elif payload[1:3] == bytes([0x09, 0x01]):
            forms["length"].append((event["len"], payload))
        elif payload[1:3] == bytes([0x08, 0x01]):
            forms["read"].append((event["len"], payload))
        elif payload[1:3] == bytes([0x06, 0x01]):
            forms["write"].append((event["len"], payload))
    assert all(forms.values()), {name: len(found) for name, found in forms.items()}
    for found in forms.values():
        for out_len, payload in found:
            dev = FakeDevice()
            with pytest.raises(LinkError):
                _link_with(dev, out_len).send(payload)
            assert dev.writes == []
