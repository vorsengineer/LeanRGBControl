"""The store trial's guard: the only packets that may reach the keyboard, and the one write."""
import logging
import random

import pytest

from leanrgbcontrol.link import LinkError
from leanrgbcontrol.onboard.guard import Refused
from leanrgbcontrol.storetrial.guard import WRITE_PREFIX, TrialLink
from leanrgbcontrol.storetrial.images import FACTORY_IMAGE, static_image

REPORT = 1025
RED = static_image((255, 0, 0))
BLUE = static_image((0, 0, 255))

OPEN_LAYERS = [0x08, 0x0D, 0x01, 0x61, 0x6D]
OPEN_EFFECT = [0x08, 0x0D, 0x01, 0x62, 0x6D]
CLOSE_0 = [0x08, 0x05, 0x01, 0x00]
CLOSE_1 = [0x08, 0x05, 0x01, 0x01]
CLOSE_2 = [0x08, 0x05, 0x01, 0x02]
SOFTWARE = [0x08, 0x01, 0x03, 0x00, 0x02, 0x00, 0x00]
HARDWARE = [0x08, 0x01, 0x03, 0x00, 0x01, 0x00, 0x00]
PING = [0x08, 0x12]
LENGTH = [0x08, 0x09, 0x01]
READ = [0x08, 0x08, 0x01]


def _padded(packet, size=REPORT - 1):
    return list(packet) + [0x00] * (size - len(packet))


def _write(image):
    return list(WRITE_PREFIX + image)


class FakeDevice:
    def __init__(self, *, write_results=(), replies=()):
        self.writes = []
        self.reads = []
        self.closed = False
        self._write_results = list(write_results)
        self._replies = list(replies)

    def write(self, data):
        self.writes.append(bytes(data))
        return self._write_results.pop(0) if self._write_results else len(data)

    def read(self, size, timeout_ms):
        self.reads.append((size, timeout_ms))
        return self._replies.pop(0) if self._replies else []

    def close(self):
        self.closed = True


def _link(image=None, **device_options):
    device = FakeDevice(**device_options)
    return device, TrialLink(device, in_len=REPORT, out_len=REPORT, image=image)


TABLE = [
    pytest.param([0x08, 0x02, 0x03, 0x00], id="get-property-03"),
    pytest.param([0x08, 0x02, 0x13, 0x00], id="get-property-13"),
    pytest.param(PING, id="ping"),
    pytest.param(OPEN_LAYERS, id="open-6D61"),
    pytest.param(OPEN_EFFECT, id="open-6D62"),
    pytest.param(LENGTH, id="length"),
    pytest.param(READ, id="read"),
    pytest.param(CLOSE_0, id="close-0"),
    pytest.param(CLOSE_1, id="close-1"),
    pytest.param(CLOSE_2, id="close-2"),
    pytest.param(SOFTWARE, id="mode-software"),
    pytest.param(HARDWARE, id="mode-hardware"),
]


@pytest.mark.parametrize("packet", TABLE)
def test_every_row_of_the_table_passes(packet):
    device, link = _link(RED)
    link.send(packet)
    link.send(bytes(packet))
    link.send(bytearray(_padded(packet, 64)))
    link.send(_padded(packet))
    assert device.writes == [bytes([0x00] + list(packet)) + bytes(REPORT - 1 - len(packet))] * 4
    assert link.write_handed is False


def test_get_property_passes_without_its_trailing_zero():
    device, link = _link()
    link.send([0x08, 0x02, 0x03])
    link.send([0x08, 0x02, 0x13])
    assert len(device.writes) == 2


def _passing(make_packet, *, before=()):
    passed = set()
    for cmd in range(256):
        device, link = _link(RED)
        for packet in before:
            link.send(packet)
        try:
            link.send(make_packet(cmd))
        except Refused:
            assert len(device.writes) == len(before)
            continue
        passed.add(cmd)
    return passed


def test_nothing_else_passes_for_any_command_byte():
    shapes = [
        (lambda cmd: [0x08, cmd], {0x12}),
        (lambda cmd: [0x08, cmd, 0x01], {0x08, 0x09}),
        (lambda cmd: [0x08, cmd, 0x03], {0x02}),
        (lambda cmd: [0x08, cmd, 0x13], {0x02}),
        (lambda cmd: [0x08, cmd, 0x02], set()),
        (lambda cmd: [0x08, cmd, 0x01, 0x01], {0x05}),
        (lambda cmd: [0x08, cmd, 0x01, 0x62, 0x6D], {0x0D}),
        (lambda cmd: [0x08, cmd, 0x01, 0x60, 0x6D], set()),
        (lambda cmd: [0x08, cmd, 0x03, 0x00, 0x02, 0x00, 0x00], {0x01}),
        (lambda cmd: [0x08, cmd, 0x01, 0x88, 0x00, 0x00, 0x00] + list(RED), {0x06}),
    ]
    for make_packet, expected in shapes:
        assert _passing(make_packet, before=[OPEN_EFFECT]) == expected
        # Padding supplies absent bytes as 00: [08 cmd 01 00 ...] is also close handle 0.
        padded_expected = expected | {0x05} if make_packet(0)[2:] == [0x01] else expected
        assert _passing(lambda cmd: _padded(make_packet(cmd)), before=[OPEN_EFFECT]) == padded_expected


def test_no_other_first_byte_passes():
    for first in range(256):
        if first == 0x08:
            continue
        for packet in ([first, 0x12], [first] + OPEN_EFFECT[1:], [first] + _write(RED)[1:]):
            device, link = _link(RED)
            link.send(OPEN_EFFECT)
            with pytest.raises(Refused):
                link.send(packet)
            assert len(device.writes) == 1


REFUSED = [
    pytest.param([0x00, 0x12], id="first-byte-00"),
    pytest.param([0x09, 0x12], id="first-byte-09"),
    pytest.param([0x07, 0x02, 0x03, 0x00], id="first-byte-07"),
    pytest.param([], id="empty"),
    pytest.param([0x08], id="device-id-only"),
    pytest.param([0x08, 0x02], id="get-property-without-number"),
    pytest.param([0x08, 0x02, 0x00, 0x00], id="get-property-00"),
    pytest.param([0x08, 0x02, 0x02, 0x00], id="get-property-02"),
    pytest.param([0x08, 0x02, 0x12, 0x00], id="get-property-12"),
    pytest.param([0x08, 0x02, 0x14, 0x00], id="get-property-14"),
    pytest.param([0x08, 0x02, 0x03, 0x01], id="get-property-high-byte"),
    pytest.param([0x08, 0x01, 0x02, 0x00, 0x02, 0x00, 0x00], id="set-property-02"),
    pytest.param([0x08, 0x01, 0x13, 0x00, 0x02, 0x00, 0x00], id="set-property-13"),
    pytest.param([0x08, 0x01, 0x03, 0x00, 0x00, 0x00, 0x00], id="set-mode-0"),
    pytest.param([0x08, 0x01, 0x03, 0x00, 0x03, 0x00, 0x00], id="set-mode-3"),
    pytest.param([0x08, 0x01, 0x03, 0x01, 0x02, 0x00, 0x00], id="set-mode-high-property-byte"),
    pytest.param([0x08, 0x0D, 0x00, 0x62, 0x6D], id="open-6D62-on-handle-0"),
    pytest.param([0x08, 0x0D, 0x02, 0x62, 0x6D], id="open-6D62-on-handle-2"),
    pytest.param([0x08, 0x0D, 0x01, 0x60, 0x6D], id="open-6D60"),
    pytest.param([0x08, 0x0D, 0x01, 0x63, 0x6D], id="open-6D63"),
    pytest.param([0x08, 0x0D, 0x01, 0x65, 0x6D], id="open-6D65"),
    pytest.param([0x08, 0x0D, 0x01, 0x22, 0x00], id="open-0022"),
    pytest.param([0x08, 0x0D, 0x01, 0x02, 0x00], id="open-0002"),
    pytest.param([0x08, 0x0D, 0x01, 0x6D, 0x62], id="open-626D-byte-swapped"),
    pytest.param([0x08, 0x0D, 0x01, 0x62], id="open-6D62-without-high-byte"),
    pytest.param([0x08, 0x0D, 0x01], id="open-without-resource"),
    pytest.param([0x08, 0x09], id="length-without-handle"),
    pytest.param([0x08, 0x09, 0x00], id="length-handle-0"),
    pytest.param([0x08, 0x08, 0x02], id="read-handle-2"),
    pytest.param([0x08, 0x05, 0x01, 0x03], id="close-handle-3"),
    pytest.param([0x08, 0x05, 0x02, 0x01], id="close-without-01"),
    pytest.param([0x08, 0x02, 0x03, 0x00, 0x01], id="get-property-trailing-non-zero"),
    pytest.param([0x08, 0x12, 0x00, 0x01], id="ping-trailing-non-zero"),
    pytest.param(OPEN_LAYERS + [0x01], id="open-6D61-trailing-non-zero"),
    pytest.param(OPEN_EFFECT + [0x00, 0x00, 0x01], id="open-6D62-late-non-zero"),
    pytest.param(LENGTH + [0x01], id="length-trailing-non-zero"),
    pytest.param(READ + [0x01], id="read-trailing-non-zero"),
    pytest.param(CLOSE_1 + [0x01], id="close-trailing-non-zero"),
    pytest.param(SOFTWARE + [0x01], id="mode-software-trailing-non-zero"),
    pytest.param(HARDWARE + [0x00, 0x01], id="mode-hardware-trailing-non-zero"),
    pytest.param([0x08, 0x07], id="command-07-bare"),
    pytest.param([0x08, 0x07, 0x01], id="command-07-handle-1"),
    pytest.param([0x08, 0x07, 0x01] + list(RED), id="command-07-with-image"),
    pytest.param([0x08, 0x07, 0x01, 0x88, 0x00, 0x00, 0x00] + list(RED), id="command-07-as-write"),
    pytest.param([0x08, 0x06], id="command-06-bare"),
    pytest.param([0x08, 0x0B], id="command-0B"),
    pytest.param([0x08, 0x15], id="command-15"),
]


@pytest.mark.parametrize("packet", REFUSED)
def test_refusals_never_reach_the_device(packet):
    device, link = _link(RED)
    link.send(OPEN_EFFECT)
    with pytest.raises(Refused):
        link.send(packet)
    with pytest.raises(Refused):
        link.send(bytes(_padded(packet)))
    assert len(device.writes) == 1
    assert link.write_handed is False


# A byte that says what is acted on is absent. Padded with zeros these become allowed packets
# (listed after each), so they are refused only as they stand.
REFUSED_WHEN_SHORT = [
    pytest.param([0x08, 0x05, 0x01], id="close-without-handle"),                    # close 0
    pytest.param([0x08, 0x01, 0x03, 0x00, 0x02, 0x00], id="set-mode-six-bytes"),    # software
    pytest.param([0x08, 0x01, 0x03, 0x00, 0x02], id="set-mode-five-bytes"),         # software
]


@pytest.mark.parametrize("packet", REFUSED_WHEN_SHORT)
def test_refusals_of_absent_target_bytes(packet):
    device, link = _link(RED)
    link.send(OPEN_EFFECT)
    with pytest.raises(Refused):
        link.send(packet)
    assert len(device.writes) == 1


def test_a_packet_longer_than_the_report_is_refused():
    device, link = _link()
    link.send(_padded(PING, REPORT - 1))                 # exactly fills the report
    with pytest.raises(Refused):
        link.send(_padded(PING, REPORT))                 # one byte too many, even though zero
    assert len(device.writes) == 1


def test_a_write_longer_than_the_report_is_refused():
    device = FakeDevice()
    link = TrialLink(device, in_len=65, out_len=65, image=RED)
    link.send(OPEN_EFFECT)
    with pytest.raises(Refused):
        link.send(_write(RED))
    assert len(device.writes) == 1
    assert link.write_handed is False


@pytest.mark.parametrize("payload", [
    pytest.param([0x08, 0x12, 256], id="value-above-255"),
    pytest.param([0x08, 0x12, -1], id="negative-value"),
    pytest.param([0x08, 0x12, 0.0], id="float"),
    pytest.param([0x08, 0x12, "0"], id="string-element"),
    pytest.param([True, 0x12], id="bool-element"),
    pytest.param((0x08, 0x12), id="tuple"),
    pytest.param("08 12", id="string"),
    pytest.param(None, id="none"),
    pytest.param(0x08, id="int"),
])
def test_a_payload_that_is_not_bytes_is_refused(payload):
    device, link = _link()
    with pytest.raises(Refused):
        link.send(payload)
    assert device.writes == []


@pytest.mark.parametrize("image", [RED, BLUE, FACTORY_IMAGE], ids=["red", "blue", "factory"])
def test_the_write_passes_once_after_an_open_of_6D62(image):
    device, link = _link(image)
    link.send(OPEN_EFFECT)
    link.send(_write(image))
    assert link.write_handed is True
    written = device.writes[-1]
    assert len(written) == REPORT
    assert written == bytes([0x00]) + WRITE_PREFIX + image + bytes(REPORT - 1 - 7 - 136)


def test_the_write_passes_with_padding_and_as_bytes():
    device, link = _link(RED)
    link.send(OPEN_EFFECT)
    link.send(bytearray(_padded(_write(RED))))
    assert device.writes[-1] == bytes([0x00]) + WRITE_PREFIX + RED + bytes(REPORT - 1 - 143)


def test_write_prefix():
    assert WRITE_PREFIX == bytes([0x08, 0x06, 0x01, 0x88, 0x00, 0x00, 0x00])


def _flip(image, position):
    changed = bytearray(image)
    changed[position] ^= 1 << (position % 8)
    return bytes(changed)


def _assert_write_refused(image, before, packet):
    device, link = _link(image)
    for earlier in before:
        link.send(earlier)
    with pytest.raises(Refused):
        link.send(packet)
    assert len(device.writes) == len(before)
    assert link.write_handed is False
    return link


@pytest.mark.parametrize("before", [
    pytest.param([], id="before-any-open"),
    pytest.param([OPEN_LAYERS], id="after-open-6D61"),
    pytest.param([OPEN_EFFECT, CLOSE_1], id="after-close-1"),
    pytest.param([OPEN_EFFECT, SOFTWARE], id="after-mode-software"),
    pytest.param([OPEN_EFFECT, HARDWARE], id="after-mode-hardware"),
    pytest.param([OPEN_EFFECT, OPEN_LAYERS], id="after-open-6D61-again"),
    pytest.param([OPEN_LAYERS, CLOSE_1, OPEN_EFFECT, CLOSE_1], id="after-open-6D62-closed"),
])
def test_the_write_is_refused_unless_handle_1_is_on_6D62(before):
    _assert_write_refused(RED, before, _write(RED))


def test_the_state_comes_back_with_a_new_open_of_6D62():
    device, link = _link(RED)
    for packet in (OPEN_EFFECT, CLOSE_1, OPEN_LAYERS, CLOSE_1, OPEN_EFFECT):
        link.send(packet)
    link.send(_write(RED))
    assert link.write_handed is True


def test_a_guard_without_an_image_refuses_every_write():
    for image in (RED, FACTORY_IMAGE):
        link = _assert_write_refused(None, [OPEN_EFFECT], _write(image))
        assert link.write_handed is False


@pytest.mark.parametrize("position", range(136))
@pytest.mark.parametrize("image", [RED, FACTORY_IMAGE], ids=["store", "restore"])
def test_the_write_is_refused_when_one_bit_of_the_image_differs(image, position):
    _assert_write_refused(image, [OPEN_EFFECT], _write(_flip(image, position)))


@pytest.mark.parametrize("guard_image, sent_image", [
    pytest.param(RED, FACTORY_IMAGE, id="store-guard-factory-image"),
    pytest.param(FACTORY_IMAGE, RED, id="restore-guard-static-image"),
    pytest.param(RED, BLUE, id="red-guard-blue-image"),
])
def test_the_write_is_refused_for_another_allowed_image(guard_image, sent_image):
    _assert_write_refused(guard_image, [OPEN_EFFECT], _write(sent_image))


@pytest.mark.parametrize("header", [
    pytest.param([0x08, 0x06, 0x01, 0x87, 0x00, 0x00, 0x00], id="length-87"),
    pytest.param([0x08, 0x06, 0x01, 0x89, 0x00, 0x00, 0x00], id="length-89"),
    pytest.param([0x08, 0x06, 0x01, 0x88, 0x01, 0x00, 0x00], id="length-high-byte-1"),
    pytest.param([0x08, 0x06, 0x01, 0x88, 0x00, 0x01, 0x00], id="length-high-byte-2"),
    pytest.param([0x08, 0x06, 0x01, 0x88, 0x00, 0x00, 0x01], id="length-high-byte-3"),
    pytest.param([0x08, 0x06, 0x00, 0x88, 0x00, 0x00, 0x00], id="handle-0"),
    pytest.param([0x08, 0x06, 0x02, 0x88, 0x00, 0x00, 0x00], id="handle-2"),
    pytest.param([0x08, 0x07, 0x01, 0x88, 0x00, 0x00, 0x00], id="command-07"),
])
def test_the_write_is_refused_with_another_header(header):
    _assert_write_refused(RED, [OPEN_EFFECT], header + list(RED))


@pytest.mark.parametrize("tail", [[0x01], [0x00, 0x00, 0xFF]], ids=["next-byte", "later-byte"])
def test_the_write_is_refused_with_a_trailing_non_zero_byte(tail):
    _assert_write_refused(RED, [OPEN_EFFECT], _write(RED) + tail)
    _assert_write_refused(RED, [OPEN_EFFECT], _padded(_write(RED) + tail))


def test_the_write_is_refused_when_the_image_is_cut_short():
    _assert_write_refused(RED, [OPEN_EFFECT], _write(RED)[:-1])


def test_a_second_write_is_refused():
    device, link = _link(RED)
    link.send(OPEN_EFFECT)
    link.send(_write(RED))
    with pytest.raises(Refused):
        link.send(_write(RED))
    link.send(CLOSE_1)
    link.send(OPEN_EFFECT)
    with pytest.raises(Refused):
        link.send(_write(RED))
    assert sum(1 for packet in device.writes if packet[2] == 0x06) == 1
    assert link.write_handed is True


def test_a_second_write_is_refused_when_the_first_hid_write_failed():
    device, link = _link(RED, write_results=[REPORT, -1])
    link.send(OPEN_EFFECT)
    with pytest.raises(LinkError):
        link.send(_write(RED))
    assert link.write_handed is True
    with pytest.raises(Refused):
        link.send(_write(RED))
    assert len(device.writes) == 2


def test_a_failed_open_does_not_allow_the_write():
    device, link = _link(RED, write_results=[-1])
    with pytest.raises(LinkError):
        link.send(OPEN_EFFECT)
    with pytest.raises(Refused):
        link.send(_write(RED))
    assert len(device.writes) == 1
    assert link.write_handed is False


def test_requests_between_the_open_and_the_write_do_not_stop_it():
    device, link = _link(RED)
    link.send(OPEN_EFFECT)
    for packet in (CLOSE_0, CLOSE_2, PING, [0x08, 0x02, 0x03, 0x00], [0x08, 0x02, 0x13],
                   LENGTH, READ, PING, CLOSE_2, LENGTH):
        link.send(packet)
    link.send(_write(RED))
    assert link.write_handed is True


def test_guard_cannot_be_created_with_another_image():
    white_header_other_colour = bytearray(FACTORY_IMAGE)
    white_header_other_colour[8:11] = bytes([0x00, 0x00, 0xFF])
    random_image = bytes(random.Random(5).randrange(256) for _ in range(136))
    for image in (FACTORY_IMAGE[:135], bytes(white_header_other_colour), random_image,
                  RED + b"\x00", b"", list(RED), "red"):
        with pytest.raises(ValueError):
            TrialLink(FakeDevice(), in_len=REPORT, out_len=REPORT, image=image)


def test_guard_cannot_be_created_with_a_static_image_changed_in_byte_5():
    changed = bytearray(RED)
    changed[5] ^= 0x01
    with pytest.raises(ValueError):
        TrialLink(FakeDevice(), in_len=REPORT, out_len=REPORT, image=bytes(changed))


def test_guard_accepts_the_two_kinds_of_image():
    for image in (FACTORY_IMAGE, RED, bytearray(BLUE), None):
        link = TrialLink(FakeDevice(), in_len=REPORT, out_len=REPORT, image=image)
        assert link.write_handed is False


def test_the_image_is_copied_when_the_guard_is_created():
    image = bytearray(RED)
    link = TrialLink(FakeDevice(), in_len=REPORT, out_len=REPORT, image=image)
    image[8:11] = bytes([0xFF, 0x00, 0x00])                    # now blue
    link.send(OPEN_EFFECT)
    with pytest.raises(Refused):
        link.send(_write(bytes(image)))
    link.send(_write(RED))
    assert link.write_handed is True


def test_read_returns_one_report():
    reply = [0x00, 0x12, 0x00] + [0x00] * 1021
    device, link = _link(replies=[reply])
    assert link.read(2000) == bytes(reply)
    assert device.reads == [(1024, 2000)]
    assert link.read(5) == b""
    assert device.reads[-1] == (1024, 5)


@pytest.mark.parametrize("asked, sent", [(0, 1), (-5, 1), (0.4, 1), (1, 1), (5000, 5000)])
def test_read_never_passes_a_time_out_below_1(asked, sent):
    device, link = _link()
    link.read(asked)
    assert device.reads == [(1024, sent)]


def test_a_reply_longer_than_the_report_is_cut():
    device = FakeDevice(replies=[[0x11] * 70])
    link = TrialLink(device, in_len=65, out_len=65, image=None)
    assert link.read(10) == bytes([0x11] * 64)


def test_report_lengths_and_write_handed_are_read_only():
    _, link = _link(RED)
    with pytest.raises(AttributeError):
        link.in_len = 65
    with pytest.raises(AttributeError):
        link.out_len = 65
    with pytest.raises(AttributeError):
        link.write_handed = True
    assert (link.in_len, link.out_len, link.write_handed) == (REPORT, REPORT, False)


def test_close_closes_the_device():
    device, link = _link()
    link.close()
    assert device.closed


def test_nothing_is_logged(caplog):
    caplog.set_level(logging.DEBUG)
    device, link = _link(RED, replies=[[0x00, 0x09, 0x00, 0x08, 0x0D, 0x88, 0x00, 0x00, 0x00]])
    link.send(OPEN_EFFECT)
    link.send(LENGTH)
    link.read(2000)
    link.send(_write(RED))
    with pytest.raises(Refused):
        link.send(_write(RED))
    with pytest.raises(Refused):
        link.send([0x08, 0x06, 0x01, 0xAB])
    assert [record for record in caplog.records if record.name.startswith("leanrgbcontrol")] == []


def test_refusal_message_shows_at_most_two_bytes():
    _, link = _link(RED)
    with pytest.raises(Refused) as info:
        link.send([0x08, 0x06, 0x01, 0xAB, 0xCD, 0xEF])
    message = str(info.value).lower()
    assert "ab" not in message and "cd" not in message and "ef" not in message
