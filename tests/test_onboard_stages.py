"""The five survey stages against the small model of a device, with the real session and guard."""
import json

import pytest

from leanrgbcontrol import wire_bragi as wb
from leanrgbcontrol.link import LinkError
from leanrgbcontrol.onboard import guard, report, stages
from leanrgbcontrol.onboard.guard import GuardedLink
from leanrgbcontrol.onboard.session import Session
from tests.onboard_fake import CLOSE, GET, LENGTH, OPEN, READ, FakeClock, FakeDevice

GET_MODE = [0x08, 0x02, 0x03, 0x00]
CLOSE_0 = [0x08, 0x05, 0x01, 0x00]
CLOSE_1 = [0x08, 0x05, 0x01, 0x01]
CLOSE_2 = [0x08, 0x05, 0x01, 0x02]
SET_HARDWARE = [0x08, 0x01, 0x03, 0x00, 0x01, 0x00, 0x00]
LEAVE = [CLOSE_0, CLOSE_1, CLOSE_2, SET_HARDWARE, GET_MODE]

K100_LIGHTING = bytes([0x12, 0x00]) + bytes(i % 256 for i in range(411))
K100_RESOURCES = {0x22: K100_LIGHTING, 0x01: bytes(range(18)), 0x2E: bytes(range(70)), 0x02: bytes(135)}
IRONCLAW_RESOURCES = {0x01: bytes(range(18)), 0x02: bytes(40)}


def make(report_len=64, *, resources=None, clock=None, interrupted=lambda: False):
    clock = clock if clock is not None else FakeClock()
    device = FakeDevice(report_len=report_len, clock=clock, resources=resources)
    link = GuardedLink(device, in_len=report_len + 1, out_len=report_len + 1)
    return Session(link, clock=clock, interrupted=interrupted), device, clock


def payloads(device):
    """What was written, as the bytes after the report id with trailing zeros removed."""
    return [list(packet[1:].rstrip(b"\x00")) for packet in device.writes]


def stripped(packet):
    return list(bytes(packet).rstrip(b"\x00"))


def tail_is_leave(device):
    return payloads(device)[-5:] == [stripped(p) for p in LEAVE]


def opens(device):
    return [p for p in payloads(device) if p[:2] == [0x08, OPEN]]


def opened(device):
    """The resource numbers of every open written, in order."""
    return [packet[4] | (packet[5] << 8) for packet in device.writes if packet[1:3] == bytes([0x08, OPEN])]


def no_sleep(_seconds):
    pass


# props

def test_props_sends_256_gets_and_nothing_else():
    session, device, _ = make()
    device.properties.update({0x02: 1000, 0x12: 0x1B4C})
    result = stages.run_props(session)
    assert payloads(device) == [stripped([0x08, 0x02, prop, 0x00]) for prop in range(256)]
    assert device.mode == wb.MODE_HARDWARE
    assert len(result.properties) == 256
    status, reply = result.properties[0x12]
    assert status == 0 and wb.reply_value(reply) == 0x1B4C
    assert result.properties[0x40][0] == 5
    assert result.properties[0x03][0] == 0
    assert result.mode_before == wb.MODE_HARDWARE
    assert result.resources == [] and result.stopped is None and result.passed is None


def test_props_records_a_missing_reply():
    session, device, _ = make()
    device.drop_reply(after=0x10)
    result = stages.run_props(session)
    assert result.properties[0x10] == (None, b"")
    assert len(device.writes) == 256


# known

def test_known_reads_the_four_resources_and_passes_for_the_keyboard():
    session, device, clock = make(1024, resources=K100_RESOURCES)
    result = stages.run_known(session, "k100air", clock=clock)
    assert [info.resource for info in result.resources] == [0x22, 0x01, 0x2E, 0x02]
    assert [info.data for info in result.resources] == [K100_RESOURCES[r] for r in (0x22, 0x01, 0x2E, 0x02)]
    assert all(info.complete for info in result.resources)
    assert result.passed is True and result.stopped is None
    assert result.mode_before == wb.MODE_HARDWARE and result.mode_after == wb.MODE_HARDWARE
    assert tail_is_leave(device)


def test_known_reads_the_four_resources_and_passes_for_the_mouse():
    session, device, clock = make(resources=IRONCLAW_RESOURCES)
    result = stages.run_known(session, "ironclaw", clock=clock)
    by_number = {info.resource: info for info in result.resources}
    assert by_number[0x01].data == IRONCLAW_RESOURCES[0x01] and by_number[0x01].complete
    assert by_number[0x22].open_status == 1 and by_number[0x2E].open_status == 1
    assert result.passed is True and result.stopped is None
    assert tail_is_leave(device)


def test_known_fails_when_the_lighting_length_is_wrong():
    resources = dict(K100_RESOURCES)
    resources[0x22] = K100_LIGHTING + bytes(3)
    session, _, clock = make(1024, resources=resources)
    result = stages.run_known(session, "k100air", clock=clock)
    assert result.passed is False and result.stopped is None


def test_known_fails_when_the_mouse_lighting_is_missing():
    session, _, clock = make(resources={0x02: bytes(40)})
    result = stages.run_known(session, "ironclaw", clock=clock)
    assert result.passed is False


def test_known_does_not_look_at_the_lighting_contents():
    resources = dict(K100_RESOURCES)
    resources[0x22] = bytes([0x13, 0x00]) + K100_LIGHTING[2:]
    session, _, clock = make(1024, resources=resources)
    result = stages.run_known(session, "k100air", clock=clock)
    assert result.passed is True


def test_known_passes_when_the_lighting_read_is_partial():
    session, device, clock = make(resources=IRONCLAW_RESOURCES)
    device.drop_reply(READ)                                 # the read of 01; 02 reads whole
    result = stages.run_known(session, "ironclaw", clock=clock)
    assert result.resources[1].resource == 0x01 and not result.resources[1].complete
    assert result.passed is True


# The keyboard as it behaved on the first run on hardware (2026-12-02)

def keyboard_as_observed(lighting_length=414):
    """02 reads whole; 22 and 2E open and measure but refuse to be read; 01 does not exist."""
    session, device, clock = make(1024, resources={0x02: bytes(range(135)), 0x22: bytes(lighting_length),
                                                   0x2E: bytes(42)})
    device.refuse_read(0x22, 9)
    device.refuse_read(0x2E, 1)
    return session, device, clock


def test_known_passes_on_the_keyboard_as_observed():
    session, device, clock = keyboard_as_observed()
    result = stages.run_known(session, "k100air", clock=clock)
    assert result.passed is True and result.stopped is None
    by_number = {info.resource: info for info in result.resources}
    assert by_number[0x22].length == 414 and by_number[0x22].unreadable_status == 9
    assert by_number[0x2E].length == 42 and by_number[0x2E].unreadable_status == 1
    assert by_number[0x01].open_status == 1
    assert by_number[0x02].complete and by_number[0x02].data == bytes(range(135))
    assert tail_is_leave(device)


@pytest.mark.parametrize("length, passed", [(412, False), (413, True), (414, True), (415, False)])
def test_known_accepts_the_colour_buffer_length_or_one_more(length, passed):
    session, _, clock = keyboard_as_observed(length)
    assert stages.run_known(session, "k100air", clock=clock).passed is passed


@pytest.mark.parametrize("length", [1, 17, 18, 19, 20, 400])
def test_known_on_the_mouse_does_not_judge_the_lighting_length(length):
    # This once pinned "18 or 19". The first run on the mouse showed that 01 opens but refuses
    # to tell its length, so the rule is now: 01 must open, its length is not judged.
    session, device, clock = make(resources={0x01: bytes(length), 0x02: bytes(40)})
    result = stages.run_known(session, "ironclaw", clock=clock)
    assert result.passed is True
    assert [info.open_status for info in result.resources if info.resource in (0x22, 0x2E)] == [1, 1]


@pytest.mark.parametrize("case", ["missing", "partial", "length 0", "not readable"])
def test_known_fails_without_a_whole_key_table(case):
    session, device, clock = keyboard_as_observed()
    if case == "missing":
        del device.resources[0x02]
    elif case == "partial":
        device.resources[0x02] = bytes(2000)                # two chunks; the second gets no reply
        device.drop_reply(READ, after=3)                    # reads before it: 22, 2E, the first of 02
    elif case == "length 0":
        device.resources[0x02] = b""
    else:
        device.refuse_read(0x02, 9)
    assert stages.run_known(session, "k100air", clock=clock).passed is False


def test_known_fails_when_the_lighting_resource_does_not_open():
    session, device, clock = keyboard_as_observed()
    device.answer_status(OPEN, 2)                           # the open of 22
    assert stages.run_known(session, "k100air", clock=clock).passed is False


# A resource that refuses to be read

def test_a_first_read_refused_is_not_readable_and_not_partial():
    session, device, clock = keyboard_as_observed()
    result = stages.run_known(session, "k100air", clock=clock)
    info = result.resources[0]
    assert info.resource == 0x22
    assert info.data is None and info.complete is False and info.unreadable_status == 9
    assert info.chunks == [(9, 1024)]


def test_read_records_a_not_readable_resource_and_goes_on():
    session, device, clock = make(resources={0x22: bytes(414), 0x02: bytes(135)})
    device.refuse_read(0x22, 9)
    result = stages.run_read(session, [0x22, 0x02], clock=clock)
    assert result.stopped is None
    assert opened(device) == [0x22, 0x02, 0x02]             # not readable: no second copy
    assert result.resources[0].unreadable_status == 9 and result.resources[1].complete
    assert tail_is_leave(device)


def test_a_second_copy_that_is_not_readable_stops_read():
    session, device, clock = make(resources={0x30: bytes(150), 0x02: bytes(10)})
    device.answer_status(READ, 9, after=3)                  # 3 chunks of the first copy, then refused
    result = stages.run_read(session, [0x30, 0x02], clock=clock)
    info = result.resources[0]
    assert result.stopped and "0030" in result.stopped and "second copy" in result.stopped
    assert "not readable (status 9)" in result.stopped
    assert info.data == bytes(150) and info.complete is False and info.copies_differ is False
    assert info.note == "second copy not readable (status 9)"
    assert opened(device) == [0x30, 0x30]
    assert tail_is_leave(device)


def test_a_failure_on_the_second_chunk_is_still_partial_and_stops_read():
    session, device, clock = make(resources={0x30: bytes(150), 0x02: bytes(10)})
    device.answer_status(READ, 9, after=1)
    result = stages.run_read(session, [0x30, 0x02], clock=clock)
    assert result.resources[0].unreadable_status is None
    assert result.resources[0].data == bytes(61) and not result.resources[0].complete
    assert result.stopped and "0030" in result.stopped and "partial" in result.stopped
    assert 0x02 not in opened(device)


def test_known_sends_nothing_else_when_the_mode_cannot_be_read():
    session, device, clock = make(resources=IRONCLAW_RESOURCES)
    device.drop_reply()
    result = stages.run_known(session, "ironclaw", clock=clock)
    assert payloads(device) == [stripped(GET_MODE)]
    assert result.stopped and "mode could not be read" in result.stopped
    assert result.mode_before is None and result.mode_after is None and result.passed is False


SET_SOFTWARE = [0x08, 0x01, 0x03, 0x00, 0x02, 0x00, 0x00]
PING = [0x08, 0x12]
LENGTH_1 = [0x08, 0x09, 0x01]
READ_1 = [0x08, 0x08, 0x01]
ENTER = [GET_MODE, CLOSE_0, CLOSE_1, CLOSE_2, SET_SOFTWARE, GET_MODE]


def open_(resource):
    return [0x08, 0x0D, 0x01, resource & 0xFF, resource >> 8]


def test_known_packet_list_on_the_keyboard_is_exact():
    session, device, clock = make(1024, resources=K100_RESOURCES)
    stages.run_known(session, "k100air", clock=clock)
    expected = list(ENTER)
    for resource, size in ((0x22, 413), (0x01, 18), (0x2E, 70), (0x02, 135)):
        expected += [GET_MODE, CLOSE_1, open_(resource), LENGTH_1] + [READ_1] * -(-size // 1021) + [CLOSE_1]
    expected += LEAVE
    assert payloads(device) == [stripped(p) for p in expected]
    assert payloads(device)[:2] == [stripped(GET_MODE), stripped(CLOSE_0)]      # one mode read at the start


def test_known_runs_leave_when_software_mode_is_not_confirmed():
    session, device, clock = make(resources=IRONCLAW_RESOURCES)
    device.answer_status(wb.CMD_SET_PROPERTY, 5)
    result = stages.run_known(session, "ironclaw", clock=clock)
    assert payloads(device) == [stripped(p) for p in ENTER + LEAVE]
    assert result.stopped and "software mode" in result.stopped
    assert result.mode_before == wb.MODE_HARDWARE and result.mode_after == wb.MODE_HARDWARE


def test_known_stops_when_the_mode_read_before_a_resource_gets_no_reply():
    session, device, clock = make(resources=IRONCLAW_RESOURCES)
    device.drop_reply(wb.CMD_GET_PROPERTY, after=2)        # start, after the set, before 22
    result = stages.run_known(session, "ironclaw", clock=clock)
    assert result.stopped and "mode" in result.stopped
    assert opened(device) == []
    assert tail_is_leave(device)


def test_a_probe_stops_when_a_ping_gets_no_reply():
    session, device, clock = make()
    device.drop_reply(wb.CMD_PING)
    result = stages.run_probe(session, 0x00, 0x3F, sleep=lambda _s: clock.advance(2.5), clock=clock)
    assert result.stopped and "ping" in result.stopped and "0001" in result.stopped
    assert opened(device) == [0x00]
    assert tail_is_leave(device)


# Ctrl+C: a request to stop

def test_an_interrupt_request_stops_a_probe_before_its_next_request():
    flag = {"set": False}
    session, device, clock = make(interrupted=lambda: flag["set"])

    def ask_to_stop_at_the_pause(_seconds):
        if len(opened(device)) == 2:
            flag["set"] = True
            flag["writes"] = len(device.writes)

    result = stages.run_probe(session, 0x00, 0x3F, sleep=ask_to_stop_at_the_pause, clock=clock)
    assert result.stopped == "interrupted"
    assert payloads(device)[flag["writes"]:] == [stripped(p) for p in LEAVE]
    assert result.mode_after == wb.MODE_HARDWARE


def test_an_interrupt_request_during_leave_does_not_shorten_it():
    flag = {"set": False}
    session, device, clock = make(interrupted=lambda: flag["set"])
    real_write = device.write

    def write(packet):
        if packet[1:4] == bytes(SET_HARDWARE[:3]) and packet[5] == 0x01:
            flag["set"] = True
        return real_write(packet)

    device.write = write
    result = stages.run_probe(session, 0x00, 0x04, sleep=no_sleep, clock=clock)
    assert result.stopped is None
    assert tail_is_leave(device) and result.mode_after == wb.MODE_HARDWARE


def test_a_keyboard_interrupt_on_the_first_leave_packet_still_sends_all_five():
    session, device, clock = make()
    real_write = device.write
    closes_of_0 = []

    def write(packet):
        written = real_write(packet)
        if stripped(packet[1:]) == stripped(CLOSE_0):
            closes_of_0.append(packet)
            if len(closes_of_0) == 2:                       # the first is in enter, the second starts leave
                raise KeyboardInterrupt
        return written

    device.write = write
    result = stages.run_probe(session, 0x00, 0x01, sleep=no_sleep, clock=clock)
    assert payloads(device)[-5:] == [stripped(p) for p in LEAVE]
    assert len(closes_of_0) == 2
    assert result.mode_after == wb.MODE_HARDWARE


# A device that stops answering

def test_props_goes_on_after_one_missing_reply_and_stops_after_two():
    session, device, clock = make()
    device.drop_reply(after=0x10)
    device.drop_reply()                                     # consulted once the first is used: 0x11
    result = stages.run_props(session, clock=clock)
    assert result.stopped and "11" in result.stopped and "no reply" in result.stopped
    assert len(device.writes) == 0x12
    assert sorted(result.properties) == list(range(0x12))


def read_case(trigger, ids=(0x01, 0x30, 0x02), resources=None):
    session, device, clock = make(resources=resources or {0x01: bytes(18), 0x30: bytes(150), 0x02: bytes(40)})
    trigger(device)
    result = stages.run_read(session, list(ids), clock=clock)
    return result, device


@pytest.mark.parametrize("name, trigger, words", [
    ("no reply to an open", lambda d: d.drop_reply(OPEN, after=2), "open"),
    ("open status 2", lambda d: d.answer_status(OPEN, 2, after=2), "status 2"),
    ("no reply to the length", lambda d: d.drop_reply(LENGTH, after=2), "length"),
    ("length status 5", lambda d: d.answer_status(LENGTH, 5, after=2), "status 5"),
    ("no reply to a chunk", lambda d: d.drop_reply(READ, after=2), "read"),
    ("second chunk status 4", lambda d: d.answer_status(READ, 4, after=3), "partial"),
    ("short chunk", lambda d: d.cut_reply(READ, 30, after=2), "partial"),
    ("no reply to the close", lambda d: d.drop_reply(CLOSE, after=3 + 2 * 2 + 1), "close"),
    ("close status 4", lambda d: d.answer_status(CLOSE, 4, after=3 + 2 * 2 + 1), "status 4"),
])
def test_read_applies_the_stop_rules(name, trigger, words):
    # 01 is read twice first; the trigger hits the first copy of 30.
    result, device = read_case(trigger)
    assert result.stopped and "0030" in result.stopped and words in result.stopped, result.stopped
    assert 0x02 not in opened(device)
    assert opened(device).count(0x30) == 1
    assert tail_is_leave(device)


def test_read_stops_when_the_second_copy_gets_no_reply():
    result, device = read_case(lambda d: d.drop_reply(READ, after=1), ids=(0x01, 0x02))
    assert result.stopped and "0001" in result.stopped
    assert opened(device) == [0x01, 0x01]
    assert tail_is_leave(device)


def test_read_goes_on_after_a_missing_resource():
    result, device = read_case(lambda d: None, ids=(0x40, 0x01))
    assert result.stopped is None
    assert [info.open_status for info in result.resources] == [1, 0]


# probe

def test_probe_sends_no_read_command():
    session, device, clock = make(resources={0x01: bytes(18), 0x22: bytes(413), 0x30: bytes(5)})
    result = stages.run_probe(session, 0x00, 0x3F, sleep=no_sleep, clock=clock)
    assert result.stopped is None
    assert not [p for p in payloads(device) if p[:2] == [0x08, READ]]
    assert all(info.data is None for info in result.resources)
    assert {info.resource: info.length for info in result.resources if info.open_status == 0} == \
        {0x01: 18, 0x22: 413, 0x30: 5}
    assert tail_is_leave(device)


def test_probe_skips_never_open_numbers():
    session, device, clock = make()
    result = stages.run_probe(session, 0x00, 0x3F, sleep=no_sleep, clock=clock)
    assert set(opened(device)).isdisjoint(guard.NEVER_OPEN)
    skipped = [info for info in result.resources if "skipped" in info.note]
    assert {info.resource for info in skipped} == {r for r in guard.NEVER_OPEN if r <= 0x3F}
    assert all(info.open_status is None for info in skipped)


def test_probe_range_is_exactly_first_to_last():
    session, device, clock = make()
    result = stages.run_probe(session, 0x40, 0xFF, sleep=no_sleep, clock=clock)
    assert [info.resource for info in result.resources] == list(range(0x40, 0x100))
    assert opened(device) == [r for r in range(0x40, 0x100) if r not in guard.NEVER_OPEN]


def test_probe_never_goes_above_the_highest_resource():
    session, device, clock = make()
    result = stages.run_probe(session, 0xFE, 0x101, sleep=no_sleep, clock=clock)
    assert opened(device) == [0xFE, 0xFF]
    assert [info.resource for info in result.resources] == [0xFE, 0xFF, 0x100, 0x101]


def test_probe_pauses_between_resources():
    session, _, clock = make()
    pauses = []
    stages.run_probe(session, 0x00, 0x04, sleep=pauses.append, clock=clock)
    assert pauses == [stages.PROBE_PAUSE_S] * 3          # 00, 01, 02, 04 opened; 03 is never opened


def stop_case(trigger, *, resources=None, first=0x00, last=0x3F, sleep=no_sleep):
    """Run probe1 with `trigger(device)` set up; return the result and the writes before the trigger's open."""
    session, device, clock = make(resources=resources or {0x01: bytes(18), 0x02: bytes(40)})
    trigger(device)
    result = stages.run_probe(session, first, last, sleep=sleep, clock=clock)
    return result, device


def assert_stopped_at(result, device, resource):
    assert result.stopped and f"{resource:04X}" in result.stopped
    assert result.resources[-1].resource == resource
    assert all(info.resource <= resource for info in result.resources)
    last_open = max(i for i, p in enumerate(payloads(device)) if p[:2] == [0x08, OPEN])
    after = payloads(device)[last_open + 1:]
    assert not [p for p in after if p[:2] == [0x08, OPEN]]
    assert tail_is_leave(device)
    assert result.mode_after == wb.MODE_HARDWARE


def test_probe_stops_on_no_reply():
    result, device = stop_case(lambda d: d.drop_reply(OPEN, after=2))   # the open of 02
    assert_stopped_at(result, device, 0x02)
    assert "no reply" in result.stopped
    assert opened(device)[-1] == 0x02


@pytest.mark.parametrize("status", [2, 4, 7, 9])
def test_probe_stops_on_an_open_status_other_than_0_1_6(status):
    result, device = stop_case(lambda d: d.answer_status(OPEN, status, after=2))
    assert_stopped_at(result, device, 0x02)
    assert f"status {status}" in result.stopped


@pytest.mark.parametrize("status", [1, 6])
def test_probe_goes_on_after_open_status_1_or_6(status):
    result, _ = stop_case(lambda d: d.answer_status(OPEN, status, after=2))
    assert result.stopped is None
    assert result.resources[2].open_status == status


def test_probe_stops_when_status_3_comes_twice():
    def trigger(device):
        device.answer_status(OPEN, 3, after=2)          # the open of 02
        device.answer_status(OPEN, 3)                   # its one retry (consulted once the first is used)
    result, device = stop_case(trigger)
    assert_stopped_at(result, device, 0x02)
    assert opened(device)[-2:] == [0x02, 0x02]


def test_probe_stops_when_the_length_request_fails_after_a_successful_open():
    result, device = stop_case(lambda d: d.answer_status(LENGTH, 5))   # the length of 01
    assert_stopped_at(result, device, 0x01)
    assert "length" in result.stopped and "status 5" in result.stopped


def test_probe_stops_when_the_length_request_gets_no_reply():
    result, device = stop_case(lambda d: d.drop_reply(LENGTH))
    assert_stopped_at(result, device, 0x01)


def test_probe_stops_when_a_close_is_answered_non_zero():
    # Enter closes 0, 1, 2; then 00: close, open, close; then 01: close, open, length, close.
    result, device = stop_case(lambda d: d.answer_status(CLOSE, 4, after=3 + 2 + 1))
    assert_stopped_at(result, device, 0x01)
    assert "close" in result.stopped and "status 4" in result.stopped


def test_probe_stops_on_a_second_fall_back_to_hardware_mode():
    holder = {}

    def fall_back(_seconds):
        holder["device"].mode = wb.MODE_HARDWARE

    session, device, clock = make()
    holder["device"] = device
    result = stages.run_probe(session, 0x00, 0x3F, sleep=fall_back, clock=clock)
    assert result.stopped and "second time" in result.stopped and "0002" in result.stopped
    assert [info.resource for info in result.resources] == [0x00, 0x01]
    assert opened(device)[-1] == 0x01
    assert tail_is_leave(device)


def test_probe_stops_after_ten_minutes():
    session, device, clock = make()

    def slow(_seconds):
        clock.advance(300)

    result = stages.run_probe(session, 0x00, 0x3F, sleep=slow, clock=clock)
    assert result.stopped and "10 minutes" in result.stopped and "0002" in result.stopped
    assert opened(device)[-1] == 0x01
    assert tail_is_leave(device)


def test_known_stops_after_ten_minutes():
    session, device, clock = make(resources=IRONCLAW_RESOURCES)
    start = clock()

    def late_clock():
        return clock() if len(device.writes) < 20 else start + stages.STAGE_LIMIT_S

    result = stages.run_known(session, "ironclaw", clock=late_clock)
    assert result.stopped and "10 minutes" in result.stopped
    assert tail_is_leave(device)


# read

def test_read_reads_each_resource_twice_and_compares():
    session, device, clock = make(resources={0x01: bytes(range(18)), 0x30: bytes(range(100))})
    result = stages.run_read(session, [0x30, 0x01], clock=clock)
    assert opened(device) == [0x30, 0x30, 0x01, 0x01]
    assert [info.resource for info in result.resources] == [0x30, 0x01]
    assert result.resources[0].data == bytes(range(100)) and result.resources[0].complete
    assert result.resources[1].data == bytes(range(18)) and result.resources[1].complete
    assert result.stopped is None and result.passed is None
    assert tail_is_leave(device)


def test_read_marks_differing_copies():
    session, device, clock = make(resources={0x30: bytes(range(100))})
    real_write = device.write

    def change_between_copies(packet):
        if len(opens(device)) == 1 and packet[2] == OPEN:
            device.resources[0x30] = bytes(100)
        return real_write(packet)

    device.write = change_between_copies
    result = stages.run_read(session, [0x30], clock=clock)
    info = result.resources[0]
    assert info.data == bytes(range(100))
    assert info.complete is False and "differ" in info.note
    assert info.copies_differ is True
    assert (info.second_open_status, info.second_close_status) == (0, 0)


def test_read_records_the_second_copys_statuses():
    session, device, clock = make(resources={0x30: bytes(range(100))})
    result = stages.run_read(session, [0x30], clock=clock)
    info = result.resources[0]
    assert info.complete and info.copies_differ is False
    assert (info.second_open_status, info.second_close_status) == (0, 0)


def test_read_of_a_missing_resource_is_recorded():
    session, device, clock = make()
    result = stages.run_read(session, [0x30], clock=clock)
    assert result.resources[0].open_status == 1 and result.resources[0].data is None
    assert result.stopped is None


def spy_on_reads(session):
    """Record (resource, limit, bytes read) of every session.read the stage makes."""
    calls = []
    real_read = session.read

    def read(resource, limit):
        info = real_read(resource, limit)
        calls.append((resource, limit, len(info.data or b"")))
        return info

    session.read = read
    return calls


def test_read_respects_the_per_resource_and_run_limits(monkeypatch):
    monkeypatch.setattr(stages, "READ_LIMIT", 200)
    monkeypatch.setattr(stages, "RUN_LIMIT", 500)
    resources = {0x30: bytes(150), 0x31: bytes(201), 0x32: bytes(120), 0x33: bytes(10)}
    session, device, clock = make(resources=resources)
    calls = spy_on_reads(session)
    result = stages.run_read(session, [0x30, 0x31, 0x32, 0x33], clock=clock)
    by_number = {info.resource: info for info in result.resources}
    assert by_number[0x30].complete
    assert by_number[0x31].data is None and by_number[0x31].length == 201     # above the per-resource limit
    assert by_number[0x32].data == bytes(120)
    assert 0x33 not in by_number
    # 150 + 150 + 120 read; 80 left is too little for the second copy of 32
    assert calls == [(0x30, 200, 150), (0x30, 200, 150), (0x31, 200, 0), (0x32, 200, 120)]
    assert sum(read for _, _, read in calls) <= 500
    assert result.stopped and "limit" in result.stopped and "0032" in result.stopped
    assert opened(device).count(0x32) == 1 and 0x33 not in opened(device)
    assert tail_is_leave(device)


def test_read_hands_each_read_only_what_is_left_of_the_run(monkeypatch):
    monkeypatch.setattr(stages, "READ_LIMIT", 200)
    monkeypatch.setattr(stages, "RUN_LIMIT", 330)
    resources = {0x30: bytes(150), 0x31: bytes(25), 0x32: bytes(5)}
    session, device, clock = make(resources=resources)
    calls = spy_on_reads(session)
    result = stages.run_read(session, [0x30, 0x31, 0x32], clock=clock)
    # 30: 150 of 330, then 150 of 180; 31: 25 of 30; 5 left is too little for its second copy
    assert calls == [(0x30, 200, 150), (0x30, 180, 150), (0x31, 30, 25)]
    assert sum(read for _, _, read in calls) <= 330
    assert result.stopped and "limit" in result.stopped and "0031" in result.stopped
    assert 0x32 not in opened(device)


def test_read_stops_exactly_at_the_run_limit(monkeypatch):
    monkeypatch.setattr(stages, "RUN_LIMIT", 300)
    session, device, clock = make(resources={0x30: bytes(150), 0x31: bytes(5)})
    calls = spy_on_reads(session)
    result = stages.run_read(session, [0x30, 0x31], clock=clock)
    assert sum(read for _, _, read in calls) == 300
    assert result.stopped and "0031" in result.stopped and "limit" in result.stopped
    assert 0x31 not in opened(device)


def test_read_checks_the_time_limit_before_the_second_copy():
    session, device, clock = make(resources={0x30: bytes(150)})
    start = clock()

    def late_clock():
        return start + (stages.STAGE_LIMIT_S if opened(device) else 0)

    result = stages.run_read(session, [0x30], clock=late_clock)
    assert result.stopped and "10 minutes" in result.stopped
    assert opened(device) == [0x30]
    assert tail_is_leave(device)


def test_props_checks_the_time_limit_before_each_property():
    session, device, clock = make()
    start = clock()

    def late_clock():
        return start + (stages.STAGE_LIMIT_S if len(device.writes) >= 10 else 0)

    result = stages.run_props(session, clock=late_clock)
    assert result.stopped and "10 minutes" in result.stopped and "property 0A" in result.stopped
    assert len(device.writes) == 10


# The close rule

def test_a_close_after_a_failed_open_is_recorded_and_not_judged():
    session, device, clock = make(resources={0x01: bytes(18)})
    device.unbound_close_status = 4
    result = stages.run_probe(session, 0x00, 0x3F, sleep=no_sleep, clock=clock)
    assert result.stopped is None
    assert [info.resource for info in result.resources] == list(range(0x40))
    missing = [info for info in result.resources if info.open_status == 1]
    assert missing and all(info.close_status == 4 for info in missing)
    assert tail_is_leave(device)


def test_a_close_after_a_failed_open_is_not_judged_in_read():
    session, device, clock = make(resources={0x01: bytes(18)})
    device.unbound_close_status = 4
    result = stages.run_read(session, [0x40, 0x01], clock=clock)
    assert result.stopped is None
    assert result.resources[0].close_status == 4 and result.resources[1].complete


# A defect in the tool

def test_a_defect_inside_a_stage_is_an_internal_error_after_leave(monkeypatch):
    session, device, clock = make(resources=IRONCLAW_RESOURCES)

    def broken_read(resource, limit):
        raise ValueError("private detail")

    monkeypatch.setattr(session, "read", broken_read)
    result = stages.run_known(session, "ironclaw", clock=clock)
    assert result.stopped == "internal error: ValueError"
    assert tail_is_leave(device) and result.mode_after == wb.MODE_HARDWARE
    assert result.leave_unanswered == 0


def test_a_defect_in_props_is_an_internal_error(monkeypatch):
    session, device, clock = make()
    monkeypatch.setattr(session, "get_property", lambda prop: (_ for _ in ()).throw(TypeError("x")))
    result = stages.run_props(session, clock=clock)
    assert result.stopped == "internal error: TypeError"


# leave in every case

def fail_one_write(device, nth):
    real_write = device.write
    calls = []

    def write(packet):
        calls.append(packet)
        return -1 if len(calls) == nth else real_write(packet)

    device.write = write


@pytest.mark.parametrize("cause", ["link error", "refused", "interrupt"])
def test_leave_runs_after_error_refusal_and_interrupt(cause, monkeypatch):
    session, device, clock = make(resources=IRONCLAW_RESOURCES)
    if cause == "link error":
        fail_one_write(device, 12)                       # the mode read before resource 01
    elif cause == "refused":
        monkeypatch.setattr(wb, "read_handle", lambda target, handle: [0x08, wb.CMD_WRITE_FIRST, handle])
    else:
        device.interrupt_on_read(30)                     # waiting for the first chunk of 01
    result = stages.run_known(session, "ironclaw", clock=clock)
    assert result.stopped
    if cause == "interrupt":
        assert result.stopped.startswith("interrupted")
    if cause == "refused":
        assert "refused" in result.stopped
        assert not [p for p in payloads(device) if p[:2] == [0x08, wb.CMD_WRITE_FIRST]]
    assert tail_is_leave(device)
    assert result.mode_after == wb.MODE_HARDWARE
    assert device.mode == wb.MODE_HARDWARE


def test_leave_runs_after_an_interrupt_in_a_probe():
    session, device, clock = make()
    device.interrupt_on_read(60)
    result = stages.run_probe(session, 0x00, 0x3F, sleep=no_sleep, clock=clock)
    assert result.stopped.startswith("interrupted")
    assert tail_is_leave(device) and result.mode_after == wb.MODE_HARDWARE


def test_every_packet_of_every_stage_passes_the_guard():
    runs = [
        lambda s, c: stages.run_props(s),
        lambda s, c: stages.run_known(s, "k100air", clock=c),
        lambda s, c: stages.run_probe(s, 0x00, 0x3F, sleep=no_sleep, clock=c),
        lambda s, c: stages.run_probe(s, 0x40, 0xFF, sleep=no_sleep, clock=c),
        lambda s, c: stages.run_read(s, [0x22, 0x01, 0x2E, 0x02], clock=c),
    ]
    for run in runs:
        session, device, clock = make(1024, resources=K100_RESOURCES)
        run(session, clock)
        assert device.writes
        for packet in device.writes:
            assert len(packet) == 1025 and packet[0] == 0x00
            guard.check(packet[1:])


# The mouse: a missing resource answers 3, and a control open tells it from a stuck device

def make_mouse(control, resources=None):
    """As make(), but a missing resource answers 3 and the session has `control`."""
    clock = FakeClock()
    device = FakeDevice(clock=clock, resources=resources or {0x01: bytes(18), 0x02: bytes(40)}, missing_status=3)
    link = GuardedLink(device, in_len=65, out_len=65)
    return Session(link, clock=clock, control=control), device, clock


def is_checked_three(info):
    return info.open_status == 3 and info.control_open_status == 0 and info.control_close_status == 0


def test_known_on_the_mouse_checks_22_and_2e_and_passes():
    session, device, clock = make_mouse(0x01)
    result = stages.run_known(session, "ironclaw", clock=clock)
    assert result.passed is True and result.stopped is None
    by_number = {info.resource: info for info in result.resources}
    for number in (0x22, 0x2E):
        assert is_checked_three(by_number[number])
        assert by_number[number].note == "not there: control 0001 opened"
    assert by_number[0x01].complete and by_number[0x02].complete
    first_mode_read = len(ENTER)
    assert payloads(device)[first_mode_read:first_mode_read + 9] == [stripped(p) for p in (
        GET_MODE, CLOSE_1, open_(0x22), CLOSE_1, open_(0x22), CLOSE_1, open_(0x01), CLOSE_1, CLOSE_1)]
    assert len(device.writes) == 41
    assert tail_is_leave(device)


# The mouse as it behaved on its first `known` run on hardware (2026-12-10)

def mouse_as_observed(control=0x01):
    """22 and 2E answer 3; 01 opens but answers its length request with status 1; 02 holds 10 bytes."""
    session, device, clock = make_mouse(control, resources={0x01: bytes(18), 0x02: bytes(range(10))})
    device.refuse_length(0x01, 1)
    return session, device, clock


def test_known_passes_on_the_mouse_as_observed():
    session, device, clock = mouse_as_observed()
    result = stages.run_known(session, "ironclaw", clock=clock)
    assert result.passed is True and result.stopped is None
    by_number = {info.resource: info for info in result.resources}
    assert is_checked_three(by_number[0x22]) and is_checked_three(by_number[0x2E])
    lighting = by_number[0x01]
    assert lighting.open_status == 0 and lighting.length is None and lighting.data is None
    assert lighting.note == "length unreadable" and lighting.close_status == 0
    assert by_number[0x02].complete and by_number[0x02].data == bytes(range(10))
    assert payloads(device).count(READ_1) == 1              # only 02 is read
    assert tail_is_leave(device)


def test_known_on_the_mouse_as_observed_still_needs_the_key_table_whole():
    session, device, clock = mouse_as_observed()
    device.refuse_read(0x02, 9)
    assert stages.run_known(session, "ironclaw", clock=clock).passed is False


def test_known_on_the_mouse_fails_when_01_does_not_open():
    session, device, clock = make(resources={0x01: bytes(18), 0x02: bytes(40)})
    device.answer_status(OPEN, 2, after=1)                  # opens: 22, then 01
    result = stages.run_known(session, "ironclaw", clock=clock)
    assert result.resources[1].resource == 0x01 and result.resources[1].open_status == 2
    assert result.passed is False


def test_the_keyboards_lighting_length_is_still_judged_when_it_cannot_be_asked():
    session, device, clock = keyboard_as_observed()
    device.refuse_length(0x22, 1)
    assert stages.run_known(session, "k100air", clock=clock).passed is False


# The mouse's probes: a resource that opens but refuses its length request is recorded, and the
# probe goes on (before this rule, probe1 on the mouse stopped at 0001)

def test_probe1_on_the_mouse_as_observed_goes_on_past_a_refused_length():
    session, device, clock = mouse_as_observed(0x02)
    result = stages.run_probe(session, 0x00, 0x3F, sleep=no_sleep, clock=clock, refused_length_goes_on=True)
    assert result.stopped is None
    by_number = {info.resource: info for info in result.resources}
    lighting = by_number[0x01]
    assert lighting.open_status == 0 and lighting.length is None and lighting.close_status == 0
    assert lighting.note == "length unreadable"
    assert by_number[0x02].length == 10
    assert len([info for info in result.resources if is_checked_three(info)]) == 53
    assert opened(device).count(0x01) == 1
    assert not [p for p in payloads(device) if p == READ_1]
    assert tail_is_leave(device)


def test_without_the_ruling_a_refused_length_stops_the_probe_as_before():
    session, device, clock = mouse_as_observed(0x02)
    result = stages.run_probe(session, 0x00, 0x3F, sleep=no_sleep, clock=clock)
    assert result.stopped == "resource 0001: the length request was answered with status 1"
    assert [info.resource for info in result.resources] == [0x00, 0x01]
    assert tail_is_leave(device)


@pytest.mark.parametrize("status", [1, 5, 6, 9])
def test_the_mouses_probe_goes_on_whatever_status_refuses_the_length(status):
    session, device, clock = make_mouse(0x02)
    device.refuse_length(0x01, status)
    result = stages.run_probe(session, 0x00, 0x3F, sleep=no_sleep, clock=clock, refused_length_goes_on=True)
    assert result.stopped is None
    assert result.resources[1].resource == 0x01 and result.resources[1].length is None


def test_the_mouses_probe_still_stops_when_the_length_request_gets_no_reply():
    session, device, clock = mouse_as_observed(0x02)
    device.drop_reply(LENGTH)
    result = stages.run_probe(session, 0x00, 0x3F, sleep=no_sleep, clock=clock, refused_length_goes_on=True)
    assert result.stopped == "resource 0001: no reply to the length request"
    assert result.resources[-1].resource == 0x01
    assert tail_is_leave(device)


def test_the_mouses_probe_still_stops_when_the_close_after_a_refused_length_fails():
    session, device, clock = mouse_as_observed(0x02)
    # closes before the one that follows 01's length request: 3 on entering, 5 for 0000 (before
    # each of its two opens, before the control, after the control, the visit's last), 1 before
    # 01's open
    device.answer_status(CLOSE, 5, after=9)
    result = stages.run_probe(session, 0x00, 0x3F, sleep=no_sleep, clock=clock, refused_length_goes_on=True)
    assert result.stopped == "resource 0001: the close was answered with status 5"
    assert tail_is_leave(device)


def test_read_on_the_mouse_still_stops_on_a_refused_length():
    session, device, clock = mouse_as_observed(0x02)
    result = stages.run_read(session, [0x01, 0x02], clock=clock)
    assert result.stopped == "resource 0001: the length request was answered with status 1"
    assert opened(device) == [0x01]
    assert tail_is_leave(device)


def test_probe1_on_the_mouse_runs_to_the_end():
    session, device, clock = make_mouse(0x02)
    result = stages.run_probe(session, 0x00, 0x3F, sleep=no_sleep, clock=clock)
    assert result.stopped is None
    assert len([info for info in result.resources if is_checked_three(info)]) == 53
    assert opened(device).count(0x02) == 54
    assert opened(device).count(0x01) == 1
    assert not [p for p in payloads(device) if p == READ_1]
    assert tail_is_leave(device)


def test_probe2_on_the_mouse_runs_to_the_end():
    session, device, clock = make_mouse(0x02)
    result = stages.run_probe(session, 0x40, 0xFF, sleep=no_sleep, clock=clock)
    assert result.stopped is None
    assert len([info for info in result.resources if is_checked_three(info)]) == 192
    assert opened(device).count(0x02) == 192
    assert tail_is_leave(device)


def test_a_mouse_stuck_from_0010_stops_there():
    session, device, clock = make_mouse(0x02)
    # 35 opens before the first open of 0010: three each for 00, 04, 07-0F; one each for 01 and 02
    device.stuck_from(36)
    result = stages.run_probe(session, 0x00, 0x3F, sleep=no_sleep, clock=clock)
    assert result.stopped and "0010" in result.stopped
    assert "also with status 3 (mode reads 2)" in result.stopped
    last = result.resources[-1]
    assert last.resource == 0x10 and last.open_status is None and last.control_open_status == 3
    by_number = {info.resource: info for info in result.resources}
    for number in [0x00, 0x04] + list(range(0x07, 0x10)):
        assert is_checked_three(by_number[number]), f"{number:02X}"
    assert opened(device)[-3:] == [0x10, 0x10, 0x02]          # nothing opened after the control
    assert tail_is_leave(device)
    assert result.mode_after == wb.MODE_HARDWARE


def test_read_on_the_mouse_stops_on_a_checked_3():
    session, device, clock = make_mouse(0x02)
    result = stages.run_read(session, [0x40, 0x01], clock=clock)
    assert result.stopped and "0040" in result.stopped
    assert "read needs every named resource to open" in result.stopped
    assert opened(device) == [0x40, 0x40, 0x02]
    assert tail_is_leave(device)


@pytest.mark.parametrize("model, status", [("keyboard", 1), ("mouse", 3)])
def test_read_stops_when_the_second_copy_does_not_open(model, status):
    if model == "keyboard":
        session, device, clock = make(resources={0x30: bytes(range(100))})
    else:
        session, device, clock = make_mouse(0x02, {0x30: bytes(range(100)), 0x02: bytes(40)})
    real_write = device.write

    def delete_before_the_second_open(packet):
        if len(opens(device)) == 1 and packet[2] == OPEN:
            device.resources.pop(0x30, None)
        return real_write(packet)

    device.write = delete_before_the_second_open
    result = stages.run_read(session, [0x30], clock=clock)
    assert result.stopped and \
        f"second copy: the open was answered with status {status} while the first copy opened" in result.stopped
    info = result.resources[0]
    assert info.data == bytes(range(100))
    assert "second copy not read" in info.note
    assert info.copies_differ is False
    assert tail_is_leave(device)
    assert info.complete is True
    if model == "keyboard":
        assert opened(device) == [0x30, 0x30]


def test_ctrl_c_while_the_control_holds_handle_1_stops_and_leaves(tmp_path):
    # 00 answers 3 twice, the control 02 opens; the stop request comes before the close after it.
    holder = {}
    clock = FakeClock()
    device = FakeDevice(clock=clock, resources={0x01: bytes(18), 0x02: bytes(40)}, missing_status=3)
    holder["device"] = device
    session = Session(GuardedLink(device, in_len=65, out_len=65), clock=clock, control=0x02,
                      interrupted=interrupted_after(holder, open_(0x02)))
    result = stages.run_probe(session, 0x00, 0x3F, sleep=no_sleep, clock=clock)
    assert result.stopped == "interrupted"
    written = payloads(device)
    assert written[written.index(stripped(open_(0x02))) + 1:] == [stripped(p) for p in LEAVE]
    assert device.handles == {}
    assert result.mode_after == wb.MODE_HARDWARE
    info = result.resources[-1]
    assert info.resource == 0x00 and info.open_status is None
    assert info.control_open_status == 0 and info.control_close_status is None
    report.write(result, tmp_path, lengths=(65, 65), product_id=0x1B4C)
    row = next(line for line in (tmp_path / "report.txt").read_text(encoding="utf-8").splitlines()
               if line.startswith("0000 "))
    assert row.split()[1] == "stopped"


def test_a_link_error_while_the_control_holds_handle_1_stops_and_leaves():
    # The write after the control open was answered (the close of handle 1) fails.
    clock = FakeClock()
    device = FakeDevice(clock=clock, resources={0x01: bytes(18), 0x02: bytes(40)}, missing_status=3)
    session = Session(GuardedLink(device, in_len=65, out_len=65), clock=clock, control=0x02)
    real_write = device.write
    failed = []

    def fail_after_the_control_open(packet):
        if not failed and stripped(open_(0x02)) in payloads(device):
            failed.append(packet)
            return -1
        return real_write(packet)

    device.write = fail_after_the_control_open
    result = stages.run_probe(session, 0x00, 0x3F, sleep=no_sleep, clock=clock)
    assert result.stopped.startswith("the link to the device failed at resource 0000")
    assert [stripped(packet[1:]) for packet in failed] == [stripped(CLOSE_1)]
    written = payloads(device)
    assert written[written.index(stripped(open_(0x02))) + 1:] == [stripped(p) for p in LEAVE]
    assert device.handles == {}
    assert result.mode_after == wb.MODE_HARDWARE


def test_every_packet_of_every_mouse_stage_passes_the_guard():
    runs = [
        (0x01, lambda s, c: stages.run_known(s, "ironclaw", clock=c)),
        (0x02, lambda s, c: stages.run_probe(s, 0x00, 0x3F, sleep=no_sleep, clock=c)),
        (0x02, lambda s, c: stages.run_probe(s, 0x40, 0xFF, sleep=no_sleep, clock=c)),
        (0x02, lambda s, c: stages.run_read(s, [0x01, 0x02], clock=c)),
    ]
    for control, run in runs:
        session, device, clock = make_mouse(control)
        run(session, clock)
        assert device.writes
        for packet in device.writes:
            assert len(packet) == 65 and packet[0] == 0x00
            guard.check(packet[1:])


# Bytes and opens before a stop are kept

def interrupted_after(holder, first, then=None):
    """A stop request that turns True once `first` was written (and `then` after it, when given)."""
    def interrupted():
        written = payloads(holder["device"])
        if stripped(first) not in written:
            return False
        return then is None or stripped(then) in written[written.index(stripped(first)):]
    return interrupted


def test_known_keeps_the_bytes_read_before_a_stop(tmp_path):
    holder = {}
    session, device, clock = make(resources={0x01: bytes(18), 0x02: bytes(range(150))},
                                  interrupted=interrupted_after(holder, open_(0x02), READ_1))
    holder["device"] = device
    result = stages.run_known(session, "ironclaw", clock=clock)
    assert result.stopped == "interrupted"
    last = result.resources[-1]
    assert last.resource == 0x02 and last.data == bytes(range(61)) and last.complete is False
    assert last.note.startswith("stopped: interrupted")
    report.write(result, tmp_path, lengths=(65, 65), product_id=0x1B4C)
    assert (tmp_path / "res-0002.bin").read_bytes() == bytes(range(61))
    entry = next(e for e in json.loads((tmp_path / "report.json").read_text(encoding="utf-8"))["resources"]
                 if e["resource"] == "0002")
    assert entry["state"] == "partial"


def test_read_keeps_the_bytes_read_before_a_link_error():
    session, device, clock = make(resources={0x30: bytes(range(150))})
    real_write = device.write
    reads = []

    def fail_the_second_read(packet):
        if packet[1:4] == bytes(READ_1):
            reads.append(packet)
            if len(reads) == 2:
                return -1
        return real_write(packet)

    device.write = fail_the_second_read
    result = stages.run_read(session, [0x30], clock=clock)
    info = result.resources[0]
    assert info.resource == 0x30 and info.data == bytes(range(61))
    assert info.note.startswith("stopped: the link to the device failed")
    assert tail_is_leave(device)
    assert result.stopped.startswith("the link to the device failed at resource 0030")


def test_a_stop_at_the_first_copys_last_close_says_the_second_copy_was_not_read():
    holder = {}
    session, device, clock = make(resources={0x30: bytes(range(50))},       # one chunk
                                  interrupted=interrupted_after(holder, open_(0x30), READ_1))
    holder["device"] = device
    result = stages.run_read(session, [0x30], clock=clock)
    assert result.stopped == "interrupted"
    info = result.resources[0]
    assert info.data == bytes(range(50)) and info.complete is True
    assert info.note == "stopped: interrupted; second copy not read"
    assert opened(device) == [0x30]
    assert tail_is_leave(device)


def test_a_probe_stopped_after_its_open_is_listed_as_existing(tmp_path):
    holder = {}
    session, device, clock = make(resources=IRONCLAW_RESOURCES, interrupted=interrupted_after(holder, open_(0x01)))
    holder["device"] = device
    result = stages.run_probe(session, 0x00, 0x3F, sleep=no_sleep, clock=clock)
    assert result.stopped == "interrupted"
    info = result.resources[-1]
    assert info.resource == 0x01 and info.open_status == 0 and info.length is None
    assert info.note == "stopped: interrupted"
    assert "0001: ?" in report.summary(result, tmp_path, lengths=(65, 65), product_id=0x1B4C)


# The report

def test_the_report_shows_checked_threes(tmp_path):
    session, _, clock = make_mouse(0x01)
    result = stages.run_known(session, "ironclaw", clock=clock)
    report.write(result, tmp_path, lengths=(65, 65), product_id=0x1B4C)
    entries = {e["resource"]: e for e in json.loads((tmp_path / "report.json").read_text(encoding="utf-8"))["resources"]}
    assert (entries["0022"]["control_open_status"], entries["0022"]["control_close_status"]) == (0, 0)
    assert (entries["0001"]["control_open_status"], entries["0001"]["control_close_status"]) == (None, None)
    keys = list(entries["0022"])
    assert keys[keys.index("close_status") + 1:keys.index("close_status") + 3] == \
        ["control_open_status", "control_close_status"]
    text = (tmp_path / "report.txt").read_text(encoding="utf-8")
    assert "3 (checked)" in text and "not there: control 0001 opened" in text
    assert "status 3 (checked): 2" in report.summary(result, tmp_path, lengths=(65, 65), product_id=0x1B4C)

    keyboard = tmp_path / "keyboard"
    keyboard.mkdir()
    session, _, clock = make(1024, resources=K100_RESOURCES)
    result = stages.run_known(session, "k100air", clock=clock)
    report.write(result, keyboard, lengths=(1025, 1025), product_id=0x1BAB)
    data = json.loads((keyboard / "report.json").read_text(encoding="utf-8"))
    assert all(e["control_open_status"] is None and e["control_close_status"] is None for e in data["resources"])
    assert "checked" not in (keyboard / "report.txt").read_text(encoding="utf-8")
    shown = report.summary(result, keyboard, lengths=(1025, 1025), product_id=0x1BAB)
    assert "checked" not in shown.split("\n", 1)[1]            # the first line is the folder, named after this test


# props

def test_props_goes_on_after_miss_reply_miss():
    session, device, clock = make()
    device.drop_reply(GET, after=0x10)
    device.drop_reply(GET, after=1)                         # consulted once the first is used: skips 0x11, drops 0x12
    result = stages.run_props(session, clock=clock)
    assert result.stopped is None
    assert len(result.properties) == 256
    assert result.properties[0x10][0] is None
    assert result.properties[0x11][0] == 5                  # the fake answers 5 to a property it does not hold
    assert result.properties[0x12][0] is None
