"""The guard: the only packets that may reach a device, and the link that enforces it."""
import logging

import pytest

from leanrgbcontrol.link import LinkError
from leanrgbcontrol.onboard import guard
from leanrgbcontrol.onboard.guard import GuardedLink, Refused, check


def _padded(packet, size):
    return list(packet) + [0x00] * (size - len(packet))


ALLOWED = [
    [0x08, 0x02, 0x00, 0x00],                          # get property 00
    [0x08, 0x02, 0x03, 0x00],                          # get property 03
    [0x08, 0x02, 0xFF, 0x00],                          # get property FF
    [0x08, 0x12],                                      # ping
    [0x08, 0x0D, 0x01, 0x00, 0x00],                    # open resource 0000 on handle 1
    [0x08, 0x0D, 0x01, 0x22, 0x00],                    # open resource 0022 on handle 1
    [0x08, 0x0D, 0x01, 0xFF, 0x00],                    # open resource 00FF on handle 1
    [0x08, 0x09, 0x01],                                # length of handle 1
    [0x08, 0x08, 0x01],                                # read handle 1
    [0x08, 0x05, 0x01, 0x00],                          # close handle 0
    [0x08, 0x05, 0x01, 0x01],                          # close handle 1
    [0x08, 0x05, 0x01, 0x02],                          # close handle 2
    [0x08, 0x01, 0x03, 0x00, 0x02, 0x00, 0x00],        # set mode software
    [0x08, 0x01, 0x03, 0x00, 0x01, 0x00, 0x00],        # set mode hardware
]

# Forms whose trailing zero bytes are left off; what they act on is still present.
ALLOWED_SHORT = [
    [0x08, 0x02, 0x03],                                # get property 03
    [0x08, 0x02, 0x00],                                # get property 00
    [0x08, 0x0D, 0x01, 0x22],                          # open resource 0022, high byte absent
    [0x08, 0x0D, 0x01, 0x00],                          # open resource 0000, high byte absent
]


def test_every_allowed_form_passes():
    for packet in ALLOWED + ALLOWED_SHORT:
        check(packet)
        check(_padded(packet, 64))
        check(_padded(packet, 1024))
        check(bytes(packet))
        check(bytearray(_padded(packet, 64)))


def test_no_other_command_byte_passes():
    # [08 cmd]: only the ping is complete with two bytes.
    expected_two = {
        0x12,   # ping
    }
    # [08 cmd 01]: only forms whose last required byte is the third.
    expected_three = {
        0x02,   # get property 01
        0x08,   # read handle 1
        0x09,   # length of handle 1
    }
    assert _passing(lambda cmd: [0x08, cmd]) == expected_two
    assert _passing(lambda cmd: [0x08, cmd, 0x01]) == expected_three


def test_no_other_command_byte_passes_when_padded():
    # Padding supplies the absent bytes as 00, so the padded packet is a different packet.
    # [08 cmd 00 ... 00]:
    expected_two = {
        0x02,   # get property 00
        0x12,   # ping
    }
    # [08 cmd 01 00 ... 00]:
    expected_three = {
        0x02,   # get property 01
        0x05,   # close handle 0
        0x08,   # read handle 1
        0x09,   # length of handle 1
        0x0D,   # open resource 0000 on handle 1
    }
    for size in (64, 1024):
        assert _passing(lambda cmd: _padded([0x08, cmd], size)) == expected_two
        assert _passing(lambda cmd: _padded([0x08, cmd, 0x01], size)) == expected_three


def _passing(make_packet):
    passed = set()
    for cmd in range(256):
        try:
            check(make_packet(cmd))
        except Refused:
            continue
        passed.add(cmd)
    return passed


REFUSED = [
    pytest.param([0x00, 0x02, 0x03, 0x00], id="first-byte-00"),
    pytest.param([0x07, 0x02, 0x03, 0x00], id="first-byte-07"),
    pytest.param([0x09, 0x02, 0x03, 0x00], id="first-byte-09"),
    pytest.param([0x0F, 0x02, 0x03, 0x00], id="first-byte-0F"),
    pytest.param([0x09, 0x12], id="ping-to-child"),
    pytest.param([], id="empty"),
    pytest.param([0x08], id="device-id-only"),
    pytest.param([0x08, 0x02, 0x03, 0x01], id="property-above-FF"),
    pytest.param([0x08, 0x02, 0x03, 0x00, 0x01], id="get-property-trailing-non-zero"),
    pytest.param([0x08, 0x12, 0x00, 0x01], id="ping-trailing-non-zero"),
    pytest.param([0x08, 0x0D, 0x00, 0x22, 0x00], id="open-on-handle-0"),
    pytest.param([0x08, 0x0D, 0x02, 0x22, 0x00], id="open-on-handle-2"),
    pytest.param([0x08, 0x0D, 0x01, 0x03, 0x00], id="open-never-03"),
    pytest.param([0x08, 0x0D, 0x01, 0x05, 0x00], id="open-never-05"),
    pytest.param([0x08, 0x0D, 0x01, 0x06, 0x00], id="open-never-06"),
    pytest.param([0x08, 0x0D, 0x01, 0x12, 0x00], id="open-never-12"),
    pytest.param([0x08, 0x0D, 0x01, 0x14, 0x00], id="open-never-14"),
    pytest.param([0x08, 0x0D, 0x01, 0x24, 0x00], id="open-never-24"),
    pytest.param([0x08, 0x0D, 0x01, 0x35, 0x00], id="open-never-35"),
    pytest.param([0x08, 0x0D, 0x01, 0x3B, 0x00], id="open-never-3B"),
    pytest.param([0x08, 0x0D, 0x01, 0x3C, 0x00], id="open-never-3C"),
    pytest.param([0x08, 0x0D, 0x01, 0x03], id="open-never-03-short"),
    pytest.param([0x08, 0x0D, 0x01, 0x00, 0x01], id="open-0100"),
    pytest.param([0x08, 0x0D, 0x01, 0x00, 0x6D], id="open-6D00"),
    pytest.param([0x08, 0x0D, 0x01, 0x5F, 0x6D], id="open-6D5F"),
    pytest.param([0x08, 0x0D, 0x01, 0x66, 0x6D], id="open-6D66"),
    pytest.param([0x08, 0x0D, 0x01, 0x6D, 0x65], id="open-656D-byte-swapped"),
    pytest.param([0x08, 0x0D, 0x01, 0xFF, 0xFF], id="open-FFFF"),
    pytest.param([0x08, 0x0D, 0x00, 0x60, 0x6D], id="open-6D60-on-handle-0"),
    pytest.param([0x08, 0x0D, 0x02, 0x60, 0x6D], id="open-6D60-on-handle-2"),
    pytest.param([0x08, 0x0D, 0x01, 0x60, 0x6D, 0x01], id="open-6D60-trailing-non-zero"),
    pytest.param([0x08, 0x0D, 0x01, 0x60, 0x6D, 0x00, 0x00, 0x01], id="open-6D60-late-non-zero"),
    pytest.param([0x08, 0x0D, 0x01, 0x22, 0x00, 0x00, 0x00, 0x01], id="open-trailing-non-zero"),
    pytest.param([0x08, 0x0D], id="open-without-handle"),
    pytest.param([0x08, 0x09], id="length-without-handle"),
    pytest.param([0x08, 0x09, 0x00], id="length-handle-0"),
    pytest.param([0x08, 0x09, 0x02], id="length-handle-2"),
    pytest.param([0x08, 0x08], id="read-without-handle"),
    pytest.param([0x08, 0x08, 0x00], id="read-handle-0"),
    pytest.param([0x08, 0x08, 0x02], id="read-handle-2"),
    pytest.param([0x08, 0x08, 0x01, 0x01], id="read-trailing-non-zero"),
    pytest.param([0x08, 0x05, 0x01, 0x03], id="close-handle-3"),
    pytest.param([0x08, 0x05, 0x02, 0x01], id="close-without-01"),
    pytest.param([0x08, 0x05, 0x01, 0x01, 0x01], id="close-trailing-non-zero"),
    pytest.param([0x08, 0x01, 0x02, 0x00, 0x02, 0x00, 0x00], id="set-property-02"),
    pytest.param([0x08, 0x01, 0x03, 0x00, 0x00, 0x00, 0x00], id="set-mode-0"),
    pytest.param([0x08, 0x01, 0x03, 0x00, 0x03, 0x00, 0x00], id="set-mode-3"),
    pytest.param([0x08, 0x01, 0x03, 0x00, 0x04, 0x00, 0x00], id="set-mode-4"),
    pytest.param([0x08, 0x01, 0x03, 0x00, 0x06, 0x00, 0x00], id="set-mode-6"),
    pytest.param([0x08, 0x01, 0x03, 0x00, 0x02, 0x00, 0x00, 0x01], id="set-mode-trailing-non-zero"),
    pytest.param([0x08, 0x01, 0x03, 0x01, 0x02, 0x00, 0x00], id="set-mode-high-property-byte"),
    pytest.param([0x08, 0x06, 0x01, 0x9D, 0x01, 0x00, 0x00, 0x12, 0x00], id="write-first"),
    pytest.param([0x08, 0x07, 0x01, 0x01, 0x02, 0x03], id="write-more"),
    pytest.param([0x08, 0x06], id="write-first-bare"),
    pytest.param([0x08, 0x07], id="write-more-bare"),
    pytest.param([0x08, 0x0F], id="command-0F"),
    pytest.param([0x08, 0x10], id="command-10"),
    pytest.param([0x08, 0x11], id="command-11"),
    pytest.param([0x08, 0x15], id="command-15"),
    pytest.param([0x08, 0x16], id="command-16"),
    pytest.param([0x08, 0x1B], id="command-1B"),
]


# A byte that says what is acted on is absent. Padded with zeros these become other packets,
# some of them allowed (listed after each), so they are refused only as they stand.
REFUSED_WHEN_SHORT = [
    pytest.param([0x08, 0x02], id="get-property-without-number"),           # padded: get property 00
    pytest.param([0x08, 0x0D, 0x01], id="open-without-resource"),           # padded: open 0000
    pytest.param([0x08, 0x05, 0x01], id="close-without-handle"),            # padded: close handle 0
    pytest.param([0x08, 0x01, 0x03, 0x00, 0x02, 0x00], id="set-mode-six-bytes"),   # padded: software
    pytest.param([0x08, 0x01, 0x03, 0x00, 0x02], id="set-mode-five-bytes"),        # padded: software
    pytest.param([0x08, 0x01, 0x03, 0x00], id="set-mode-four-bytes"),       # padded: mode 0, refused
]


@pytest.mark.parametrize("packet", REFUSED)
def test_refusals(packet):
    with pytest.raises(Refused):
        check(packet)
    with pytest.raises(Refused):
        check(bytes(_padded(packet, 1024)))


@pytest.mark.parametrize("packet", REFUSED_WHEN_SHORT)
def test_refusals_of_absent_target_bytes(packet):
    with pytest.raises(Refused):
        check(packet)


@pytest.mark.parametrize("payload", [
    pytest.param([0x08, 0x12, 256], id="value-above-255"),
    pytest.param([0x08, 0x12, -1], id="negative-value"),
    pytest.param([0x08, 0x02, 0x03, 0x100], id="value-above-255-in-form"),
    pytest.param([0x08, 0x12, 0.0], id="float"),
    pytest.param([0x08, 0x12, "0"], id="string-element"),
    pytest.param([True, 0x12], id="bool-element"),
    pytest.param("08 12", id="string"),
    pytest.param(None, id="none"),
    pytest.param(0x08, id="int"),
])
def test_values_that_are_not_bytes_are_refused(payload):
    with pytest.raises(Refused):
        check(payload)


SIX_FILES = (0x6D60, 0x6D61, 0x6D62, 0x6D63, 0x6D64, 0x6D65)


@pytest.mark.parametrize("number", SIX_FILES, ids=[f"{n:04X}" for n in SIX_FILES])
def test_the_listed_files_may_be_opened_on_handle_1(number):
    packet = [0x08, 0x0D, 0x01, number & 0xFF, number >> 8]
    check(packet)
    check(bytes(packet))
    check(_padded(packet, 64))
    check(bytearray(_padded(packet, 1024)))


def test_the_listed_files_reach_the_device_through_the_link():
    device = FakeDevice()
    link = GuardedLink(device, in_len=1025, out_len=1025)
    link.send([0x08, 0x0D, 0x01, 0x60, 0x6D])
    assert device.writes == [bytes([0x00, 0x08, 0x0D, 0x01, 0x60, 0x6D]) + bytes(1019)]


def test_only_the_six_listed_numbers_above_ff_can_be_opened():
    passed = set()
    for number in range(0x100, 0x10000):
        try:
            check([0x08, 0x0D, 0x01, number & 0xFF, number >> 8])
        except Refused:
            continue
        passed.add(number)
    assert passed == set(SIX_FILES)


def test_every_never_open_number_is_still_refused():
    for number in guard.NEVER_OPEN:
        with pytest.raises(Refused):
            check([0x08, 0x0D, 0x01, number & 0xFF, number >> 8])


def test_listed_files_is_exactly_the_six_numbers():
    assert guard.LISTED_FILES == frozenset(SIX_FILES)
    assert isinstance(guard.LISTED_FILES, frozenset)
    assert guard.LISTED_FILES.isdisjoint(guard.NEVER_OPEN)


def test_limits_are_module_constants():
    assert guard.MAX_RESOURCE == 0x00FF
    assert guard.NEVER_OPEN == frozenset({0x03, 0x05, 0x06, 0x12, 0x14, 0x24, 0x35, 0x3B, 0x3C})
    assert isinstance(guard.NEVER_OPEN, frozenset)
    assert guard.READ_HANDLE == 1


def test_refusal_message_shows_at_most_two_bytes():
    with pytest.raises(Refused) as info:
        check([0x08, 0x06, 0x01, 0xAB, 0xCD, 0xEF])
    message = str(info.value).lower()
    assert "ab" not in message and "cd" not in message and "ef" not in message


class FakeDevice:
    def __init__(self, *, write_result=None, replies=()):
        self.writes = []
        self.reads = []
        self.closed = False
        self._write_result = write_result
        self._replies = list(replies)

    def write(self, data):
        self.writes.append(bytes(data))
        return len(data) if self._write_result is None else self._write_result

    def read(self, size, timeout_ms):
        self.reads.append((size, timeout_ms))
        return self._replies.pop(0) if self._replies else []

    def close(self):
        self.closed = True


def test_send_writes_padded_packet():
    device = FakeDevice()
    link = GuardedLink(device, in_len=65, out_len=65)
    link.send([0x08, 0x02, 0x03, 0x00])
    assert device.writes == [bytes([0x00, 0x08, 0x02, 0x03, 0x00]) + bytes(60)]
    assert len(device.writes[0]) == 65


def test_send_accepts_bytes_and_padded_payloads():
    device = FakeDevice()
    link = GuardedLink(device, in_len=1025, out_len=1025)
    link.send(bytes([0x08, 0x12]))
    link.send(bytearray(_padded([0x08, 0x09, 0x01], 1024)))
    assert device.writes == [
        bytes([0x00, 0x08, 0x12]) + bytes(1022),
        bytes([0x00, 0x08, 0x09, 0x01]) + bytes(1021),
    ]


@pytest.mark.parametrize("packet", REFUSED + REFUSED_WHEN_SHORT)
def test_refused_packet_never_reaches_the_device(packet):
    device = FakeDevice()
    link = GuardedLink(device, in_len=65, out_len=65)
    with pytest.raises(Refused):
        link.send(packet)
    assert device.writes == []


def test_packet_longer_than_the_report_is_refused():
    device = FakeDevice()
    link = GuardedLink(device, in_len=65, out_len=65)
    link.send(_padded([0x08, 0x12], 64))                  # exactly fills the report
    with pytest.raises(Refused):
        link.send(_padded([0x08, 0x12], 65))              # one byte too many, even though zero
    assert len(device.writes) == 1


def test_failed_write_raises_link_error():
    device = FakeDevice(write_result=-1)
    link = GuardedLink(device, in_len=65, out_len=65)
    with pytest.raises(LinkError):
        link.send([0x08, 0x12])


def test_read_returns_one_report():
    reply = [0x00, 0x12, 0x00] + [0x00] * 61
    device = FakeDevice(replies=[reply])
    link = GuardedLink(device, in_len=65, out_len=65)
    assert link.read(2000) == bytes(reply)
    assert device.reads == [(64, 2000)]
    assert link.read(5) == b""                            # time-out
    assert device.reads[-1] == (64, 5)
    assert link.in_len == 65 and link.out_len == 65


@pytest.mark.parametrize("asked, sent", [(0, 1), (-5, 1), (0.4, 1), (1, 1), (2000, 2000)])
def test_read_never_passes_a_time_out_below_1(asked, sent):
    device = FakeDevice()
    GuardedLink(device, in_len=65, out_len=65).read(asked)
    assert device.reads == [(64, sent)]


def test_a_reply_longer_than_the_report_is_cut():
    device = FakeDevice(replies=[[0x08, 0x02, 0x00] + [0x11] * 70])
    assert GuardedLink(device, in_len=65, out_len=65).read(10) == bytes([0x08, 0x02, 0x00] + [0x11] * 61)


def test_report_lengths_are_read_only():
    link = GuardedLink(FakeDevice(), in_len=65, out_len=65)
    with pytest.raises(AttributeError):
        link.in_len = 1025
    with pytest.raises(AttributeError):
        link.out_len = 1025
    assert (link.in_len, link.out_len) == (65, 65)


def test_a_tuple_payload_is_refused():
    device = FakeDevice()
    with pytest.raises(Refused):
        GuardedLink(device, in_len=65, out_len=65).send((0x08, 0x12))
    with pytest.raises(Refused):
        guard.check((0x08, 0x12))
    assert device.writes == []


def test_close_closes_the_device():
    device = FakeDevice()
    GuardedLink(device, in_len=65, out_len=65).close()
    assert device.closed


def test_nothing_is_logged(caplog):
    caplog.set_level(logging.DEBUG)
    device = FakeDevice(replies=[[0x00, 0x09, 0x00, 0xAA, 0xBB, 0x9D, 0x01, 0x00, 0x00]])
    link = GuardedLink(device, in_len=65, out_len=65)
    link.send([0x08, 0x09, 0x01])
    link.read(2000)
    link.read(0)
    with pytest.raises(Refused):
        link.send([0x08, 0x06, 0x01, 0xAB])
    assert [record for record in caplog.records if record.name.startswith("leanrgbcontrol")] == []
