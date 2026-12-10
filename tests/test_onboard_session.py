"""The session: one request and its reply, software mode in and out, one resource probed or read."""
import dataclasses
import math
import signal

import pytest

from leanrgbcontrol import wire_bragi as wb
from leanrgbcontrol.onboard import guard
from leanrgbcontrol.onboard import session as session_module
from leanrgbcontrol.onboard.guard import GuardedLink
from leanrgbcontrol.onboard.session import PING_AFTER_S, REPLY_TIMEOUT_MS, ModeUnreadable, ResourceInfo, Session, Stop
from tests.onboard_fake import CLOSE, GET, LENGTH, OPEN, READ, FakeClock, FakeDevice

GET_MODE = [0x08, 0x02, 0x03, 0x00]
CLOSE_0 = [0x08, 0x05, 0x01, 0x00]
CLOSE_1 = [0x08, 0x05, 0x01, 0x01]
CLOSE_2 = [0x08, 0x05, 0x01, 0x02]
SET_SOFTWARE = [0x08, 0x01, 0x03, 0x00, 0x02, 0x00, 0x00]
SET_HARDWARE = [0x08, 0x01, 0x03, 0x00, 0x01, 0x00, 0x00]
PING = [0x08, 0x12]
LENGTH_1 = [0x08, 0x09, 0x01]
READ_1 = [0x08, 0x08, 0x01]

ENTER = [GET_MODE, CLOSE_0, CLOSE_1, CLOSE_2, SET_SOFTWARE, GET_MODE]
LEAVE = [CLOSE_0, CLOSE_1, CLOSE_2, SET_HARDWARE, GET_MODE]


def open_(resource):
    return [0x08, 0x0D, 0x01, resource & 0xFF, resource >> 8]


def packets(device, payloads):
    """The padded output reports `payloads` become on the wire."""
    return [bytes([0x00] + p) + bytes(device.out_len - 1 - len(p)) for p in payloads]


def make(report_len=64, *, mode=wb.MODE_HARDWARE, resources=None, clock=None):
    clock = clock if clock is not None else FakeClock()
    device = FakeDevice(report_len=report_len, clock=clock, mode=mode, resources=resources)
    link = GuardedLink(device, in_len=report_len + 1, out_len=report_len + 1)
    return Session(link, clock=clock), device, clock


def in_software(**kwargs):
    return make(mode=wb.MODE_SOFTWARE, **kwargs)


def reply(*data, size=64):
    return bytes(data) + bytes(size - len(data))


# Requests and replies

class TimeoutSpy:
    """Wraps a GuardedLink and records the time-out of every read the session asks for."""

    def __init__(self, link):
        self._link = link
        self.timeouts = []
        self.in_len = link.in_len
        self.out_len = link.out_len

    def send(self, payload):
        self._link.send(payload)

    def read(self, timeout_ms):
        self.timeouts.append(timeout_ms)
        return self._link.read(timeout_ms)


def test_the_session_never_asks_for_a_read_below_1_ms():
    clock = FakeClock()
    device = FakeDevice(clock=clock, resources={0x22: bytes(200)})
    spy = TimeoutSpy(GuardedLink(device, in_len=65, out_len=65))
    session = Session(spy, clock=clock)
    device.queue_input([0x08, 0x12, 0x00])
    device.stray_reply([0x08, 0x12, 0x00], command=wb.CMD_PING)
    session.enter()
    clock.advance(3)
    session.before_resource()
    session.probe(0x22)
    session.read(0x22, limit=1000)
    session.leave()
    assert spy.timeouts and min(spy.timeouts) >= 1
    assert 1 in spy.timeouts                              # waiting input is discarded with 1 ms reads
    assert min(timeout for _, timeout in device.reads) >= 1


def test_no_read_when_no_time_is_left_after_a_stray_reply():
    times = iter([10.0, 11.9995])                         # sent at 10.0; the stray came with 0.5 ms left
    device = FakeDevice(report_len=64)
    session = Session(GuardedLink(device, in_len=65, out_len=65), clock=lambda: next(times))
    device.stray_reply([0x08, 0x12, 0x00])
    assert session.request(GET_MODE) is None
    assert device.reads[1:] == [(64, 2000)]


def test_waiting_input_is_discarded_before_a_request():
    session, device, _ = make()
    device.queue_input([0x08, 0x02, 0x00, 0x07, 0x00], [0x08, 0x02, 0x00, 0x09, 0x00])
    answer = session.request(GET_MODE)
    assert answer == reply(0x08, 0x02, 0x00, 0x01, 0x00)
    assert device.writes == packets(device, [GET_MODE])
    assert device.reads == [(64, 1), (64, 1), (64, 1), (64, REPLY_TIMEOUT_MS)]


def test_discarding_is_bounded_and_the_request_is_then_not_sent():
    session, device, _ = make()
    device.queue_input(*[[0x08, 0x12, 0x00]] * 40)
    assert session.request(GET_MODE) is None              # input keeps arriving: counts as failed
    assert device.reads == [(64, 1)] * 16
    assert device.writes == []


def test_inside_leave_the_request_is_sent_despite_waiting_input():
    session, device, _ = in_software()
    device.queue_input(*[[0x08, 0x12, 0x00]] * 100)
    session.leave()
    assert device.writes == packets(device, LEAVE)
    assert device.mode == wb.MODE_HARDWARE


def test_an_interrupt_request_stops_before_anything_is_sent():
    flag = {"set": False}
    clock = FakeClock()
    device = FakeDevice(clock=clock)
    session = Session(GuardedLink(device, in_len=65, out_len=65), clock=clock, interrupted=lambda: flag["set"])
    assert session.mode() == wb.MODE_HARDWARE
    flag["set"] = True
    with pytest.raises(Stop, match="^interrupted$"):
        session.request(PING)
    assert device.writes == packets(device, [GET_MODE])


def test_leave_ignores_the_interrupt_request():
    flag = {"set": True}
    device = FakeDevice(mode=wb.MODE_SOFTWARE)
    session = Session(GuardedLink(device, in_len=65, out_len=65), clock=device.clock, interrupted=lambda: flag["set"])
    assert session.leave() == wb.MODE_HARDWARE
    assert device.writes == packets(device, LEAVE)


def test_stray_reply_is_discarded_and_nothing_is_resent():
    session, device, _ = make()
    device.stray_reply([0x08, 0x12, 0x00])
    assert session.request(GET_MODE) == reply(0x08, 0x02, 0x00, 0x01, 0x00)
    assert device.writes == packets(device, [GET_MODE])
    assert device.reads[-2:] == [(64, REPLY_TIMEOUT_MS), (64, REPLY_TIMEOUT_MS)]


def test_at_most_three_reads_per_request():
    session, device, _ = make()
    device.stray_reply([0x08, 0x12, 0x00], [0x08, 0x12, 0x00], [0x08, 0x12, 0x00])
    assert session.request(GET_MODE) is None
    assert device.reads[1:] == [(64, REPLY_TIMEOUT_MS)] * 3
    assert len(device.writes) == 1


def test_after_a_stray_reply_only_the_rest_of_the_two_seconds_is_waited():
    times = iter([10.0, 10.5])                            # sent at 10.0; the stray came at 10.5
    device = FakeDevice(report_len=64)
    session = Session(GuardedLink(device, in_len=65, out_len=65), clock=lambda: next(times))
    device.stray_reply([0x08, 0x12, 0x00])
    assert session.request(GET_MODE) is not None
    assert device.reads[1:] == [(64, 2000), (64, 1500)]


def test_no_reply_gives_none_after_the_timeout():
    session, device, clock = make()
    device.drop_reply()
    assert session.request(GET_MODE) is None
    assert device.reads == [(64, 1), (64, REPLY_TIMEOUT_MS)]
    assert clock() == pytest.approx(2.001)                 # 1 ms discard read, then 2 s
    assert len(device.writes) == 1


def test_reply_under_three_bytes_fails():
    session, device, _ = make()
    device.cut_reply(GET, 2)
    assert session.request(GET_MODE) is None
    assert len(device.writes) == 1


@pytest.mark.parametrize("first", [0x08, 0x00])
def test_reply_first_byte_08_or_00_is_accepted_and_recorded(first):
    session, device, _ = make()
    device.reply_first_byte = first
    assert session.mode() == wb.MODE_HARDWARE
    assert session.reply_first_bytes == {first}


def test_other_first_byte_is_discarded():
    session, device, _ = make()
    device.stray_reply([0x09, 0x02, 0x00, 0x02, 0x00])
    assert session.mode() == wb.MODE_HARDWARE
    assert session.reply_first_bytes == {0x08}
    assert len(device.writes) == 1


def test_late_reply_is_not_taken_for_the_next_request():
    session, device, _ = in_software(resources={0x22: bytes(range(10))})
    device.delay_reply(LENGTH)                            # arrives during the next request
    session.request(CLOSE_1)
    session.request(open_(0x22))
    assert session.request(LENGTH_1) is None
    answer = session.request(READ_1)
    assert answer[:3] == bytes([0x08, 0x08, 0x00])
    assert answer[3:13] == bytes(range(10))
    assert len(device.writes) == 4


def test_get_property_returns_status_and_reply():
    session, device, _ = make()
    device.properties[0x12] = 0x1BAB
    assert session.get_property(0x12) == (0, reply(0x08, 0x02, 0x00, 0xAB, 0x1B))
    assert session.get_property(0x40) == (5, reply(0x08, 0x02, 0x05))
    device.drop_reply()
    assert session.get_property(0x12) == (None, b"")


# Entering and leaving software mode

def test_enter_sends_close_0_1_2_then_set_software_then_reads_back():
    session, device, _ = make()
    assert session.enter() == wb.MODE_HARDWARE
    assert device.writes == packets(device, ENTER)
    assert device.mode == wb.MODE_SOFTWARE


def test_enter_stops_when_the_mode_cannot_be_read_and_sends_nothing_else():
    session, device, _ = make()
    device.drop_reply(GET)
    with pytest.raises(ModeUnreadable):
        session.enter()
    assert device.writes == packets(device, [GET_MODE])


def test_enter_stops_when_the_mode_is_not_2_afterwards():
    session, device, _ = make()
    device.answer_status(wb.CMD_SET_PROPERTY, 5)
    with pytest.raises(Stop) as stop:
        session.enter()
    assert not isinstance(stop.value, ModeUnreadable)
    assert device.writes == packets(device, ENTER)


def test_enter_returns_the_mode_read_at_the_start():
    session, device, _ = make()
    assert session.enter() == wb.MODE_HARDWARE
    assert device.writes[:1] == packets(device, [GET_MODE])
    assert device.writes.count(packets(device, [GET_MODE])[0]) == 2       # once before, once after the set


def test_leave_sends_close_0_1_2_then_set_hardware_then_reads_back():
    session, device, _ = in_software()
    assert session.leave() == wb.MODE_HARDWARE
    assert device.writes == packets(device, LEAVE)


def test_leave_never_raises_on_link_errors():
    session, device, _ = in_software()
    device.broken = True
    assert session.leave() is None


def test_leave_never_raises_on_refused_packets():
    device = FakeDevice(report_len=64, out_len=2, mode=wb.MODE_SOFTWARE)
    session = Session(GuardedLink(device, in_len=65, out_len=2), clock=device.clock)
    assert session.leave() is None                        # every leave packet is too long for the report
    assert device.writes == []


def test_leave_never_raises_without_replies():
    session, device, _ = in_software()
    for _ in range(5):
        device.drop_reply()
    assert session.leave() is None
    assert device.writes == packets(device, LEAVE)


def test_leave_goes_on_after_one_step_fails():
    session, device, _ = in_software()
    real_write = device.write
    calls = []

    def write_failing_first(packet):
        calls.append(packet)
        return -1 if len(calls) == 1 else real_write(packet)

    device.write = write_failing_first
    assert session.leave() == wb.MODE_HARDWARE
    assert device.writes == packets(device, LEAVE[1:])


def test_leave_completes_despite_keyboard_interrupt():
    session, device, _ = in_software()
    device.interrupt_on_read(2)                           # while waiting for the reply to close 0
    assert session.leave() == wb.MODE_HARDWARE
    assert device.writes == packets(device, LEAVE)


def test_leave_completes_despite_keyboard_interrupt_on_the_last_read():
    session, device, _ = in_software()
    device.interrupt_on_read(10)                          # while waiting for the mode read back
    assert session.leave() is None
    assert device.writes == packets(device, LEAVE)
    assert device.mode == wb.MODE_HARDWARE


def test_leave_completes_despite_keyboard_interrupt_on_its_first_packet():
    session, device, _ = in_software()
    device.interrupt_after_write(1)                       # raised once close 0 has been written
    assert session.leave() == wb.MODE_HARDWARE
    assert device.writes == packets(device, LEAVE)
    assert session.leave_unanswered == 1


def test_leave_does_not_touch_signal_handling():
    before = signal.getsignal(signal.SIGINT)
    session, _, _ = in_software()
    session.leave()
    assert signal.getsignal(signal.SIGINT) is before
    assert "signal" not in vars(session_module)


def test_leave_counts_the_steps_without_a_reply():
    session, device, _ = in_software()
    device.drop_reply(CLOSE, after=1)
    device.drop_reply(wb.CMD_SET_PROPERTY)
    assert session.leave() == wb.MODE_HARDWARE
    assert session.leave_unanswered == 2
    device.mode = wb.MODE_SOFTWARE
    assert session.leave() == wb.MODE_HARDWARE
    assert session.leave_unanswered == 0
    for _ in range(5):
        device.drop_reply()
    assert session.leave() is None
    assert session.leave_unanswered == 5


# Before each resource

def test_ping_is_sent_when_more_than_two_seconds_passed():
    session, device, clock = make()
    session.enter()
    clock.advance(PING_AFTER_S)
    session.before_resource()                             # exactly 2 s: no ping
    clock.advance(PING_AFTER_S + 0.1)
    session.before_resource()
    assert device.writes == packets(device, ENTER + [GET_MODE, PING, GET_MODE])


def test_one_reentry_when_the_device_fell_back():
    session, device, _ = make()
    session.enter()
    device.mode = wb.MODE_HARDWARE
    session.before_resource()
    assert device.writes == packets(device, ENTER + ENTER)
    assert device.mode == wb.MODE_SOFTWARE


def test_reentry_stops_when_the_mode_is_not_2_afterwards():
    session, device, _ = make()
    session.enter()
    device.mode = wb.MODE_HARDWARE
    device.answer_status(wb.CMD_SET_PROPERTY, 5)
    with pytest.raises(Stop):
        session.before_resource()


def test_unreadable_mode_before_a_resource_stops_and_is_not_a_fallback():
    session, device, _ = make()
    session.enter()
    device.drop_reply(GET)
    with pytest.raises(Stop, match="mode"):
        session.before_resource()
    assert device.writes == packets(device, ENTER + [GET_MODE])


def test_a_ping_without_a_reply_stops():
    session, device, clock = make()
    session.enter()
    clock.advance(PING_AFTER_S + 0.1)
    device.drop_reply(wb.CMD_PING)
    with pytest.raises(Stop, match="ping"):
        session.before_resource()
    assert device.writes == packets(device, ENTER + [PING])


def test_second_fallback_stops():
    session, device, _ = make()
    session.enter()
    device.mode = wb.MODE_HARDWARE
    session.before_resource()                             # the one re-entry
    device.fall_back_after(1)
    session.request(PING)                                 # the device falls back after this request
    before = len(device.writes)
    with pytest.raises(Stop):
        session.before_resource()
    assert device.writes[before:] == packets(device, [GET_MODE])


# Probing a resource

def test_probe_of_a_present_resource():
    session, device, _ = in_software(resources={0x22: bytes(413)})
    info = session.probe(0x22)
    assert device.writes == packets(device, [CLOSE_1, open_(0x22), LENGTH_1, CLOSE_1])
    assert info.resource == 0x22
    assert info.open_status == 0
    assert info.length == 413
    assert info.length_reply == reply(0x08, 0x09, 0x00, 0x00, 0x00, 0x9D, 0x01, 0x00, 0x00)
    assert info.close_status == 0
    assert info.data is None and info.complete is False and info.chunks == []


def test_probe_of_a_missing_resource():
    session, device, _ = in_software()
    info = session.probe(0x30)
    assert device.writes == packets(device, [CLOSE_1, open_(0x30), CLOSE_1])
    assert info.open_status == 1
    assert info.length_reply is None and info.length is None
    assert info.close_status == 0


def test_open_without_reply_is_recorded_and_the_handle_closed():
    session, device, _ = in_software(resources={0x22: bytes(10)})
    device.drop_reply(OPEN)
    info = session.probe(0x22)
    assert info.open_status is None
    assert device.writes == packets(device, [CLOSE_1, open_(0x22), CLOSE_1])


def test_status_3_closes_and_retries_once_then_stops():
    session, device, _ = in_software(resources={0x22: bytes(10)})
    device.answer_status(OPEN, 3)
    device.answer_status(OPEN, 3)
    with pytest.raises(Stop):
        session.probe(0x22)
    assert device.writes == packets(device, [CLOSE_1, open_(0x22), CLOSE_1, open_(0x22)])


def test_status_3_once_then_the_open_succeeds():
    session, device, _ = in_software(resources={0x22: bytes(10)})
    device.answer_status(OPEN, 3)
    info = session.probe(0x22)
    assert info.open_status == 0 and info.length == 10
    assert device.writes == packets(device, [CLOSE_1, open_(0x22), CLOSE_1, open_(0x22), LENGTH_1, CLOSE_1])


def test_length_reply_under_nine_bytes_is_unreadable():
    session, device, _ = in_software(resources={0x22: bytes(10)})
    device.cut_reply(LENGTH, 8)
    info = session.read(0x22, limit=100)
    assert info.length is None
    assert info.length_reply == bytes([0x08, 0x09, 0x00, 0x00, 0x00, 0x0A, 0x00, 0x00])
    assert info.data is None
    assert device.writes == packets(device, [CLOSE_1, open_(0x22), LENGTH_1, CLOSE_1])


def test_length_request_failing_is_recorded():
    session, device, _ = in_software(resources={0x22: bytes(10)})
    device.answer_status(LENGTH, 5)
    info = session.probe(0x22)
    assert info.length is None
    assert info.length_reply == reply(0x08, 0x09, 0x05)
    assert info.close_status == 0
    device.drop_reply(LENGTH)
    info = session.probe(0x22)
    assert info.length is None and info.length_reply is None


def test_close_status_is_recorded():
    session, device, _ = in_software(resources={0x22: bytes(10)})
    device.answer_status(CLOSE, 4, after=1)               # the close after the length
    assert session.probe(0x22).close_status == 4
    device.drop_reply(CLOSE, after=1)
    assert session.probe(0x22).close_status is None


# Reading a resource

def test_reads_whole_resource_in_61_byte_chunks():
    contents = bytes(i % 251 for i in range(300))
    session, device, _ = in_software(resources={0x22: contents})
    info = session.read(0x22, limit=1000)
    assert info.data == contents
    assert info.complete is True
    assert info.chunks == [(0, 64)] * 5
    assert device.writes == packets(device, [CLOSE_1, open_(0x22), LENGTH_1] + [READ_1] * 5 + [CLOSE_1])


def test_reads_whole_resource_in_1021_byte_chunks():
    contents = bytes([0x12, 0x00]) + bytes(i % 256 for i in range(411))
    session, device, _ = in_software(report_len=1024, resources={0x22: contents})
    info = session.read(0x22, limit=65536)
    assert info.data == contents and info.complete is True
    assert info.chunks == [(0, 1024)]
    assert device.writes == packets(device, [CLOSE_1, open_(0x22), LENGTH_1, READ_1, CLOSE_1])


@pytest.mark.parametrize("size, limit", [(0, 100), (101, 100)])
def test_length_zero_or_above_limit_is_not_read(size, limit):
    session, device, _ = in_software(resources={0x22: bytes(size)})
    info = session.read(0x22, limit=limit)
    assert info.length == size
    assert info.data is None and info.complete is False
    assert device.writes == packets(device, [CLOSE_1, open_(0x22), LENGTH_1, CLOSE_1])


def test_short_read_reply_gives_partial():
    contents = bytes(range(200))
    session, device, _ = in_software(resources={0x22: contents})
    device.cut_reply(READ, 40, after=1)
    info = session.read(0x22, limit=1000)
    assert info.data == contents[:61]
    assert info.complete is False
    assert info.chunks == [(0, 64), (0, 40)]
    assert device.writes[-1] == packets(device, [CLOSE_1])[0]
    assert info.close_status == 0


def test_nonzero_read_status_gives_partial():
    session, device, _ = in_software(resources={0x22: bytes(range(200))})
    device.answer_status(READ, 4, after=1)
    info = session.read(0x22, limit=1000)
    assert info.data == bytes(range(61))
    assert info.complete is False
    assert info.chunks == [(0, 64), (4, 64)]
    assert device.writes[-1] == packets(device, [CLOSE_1])[0]


def test_timeout_mid_read_gives_partial_and_closes():
    contents = bytes(range(200))
    session, device, _ = in_software(resources={0x22: contents})
    device.drop_reply(READ, after=2)
    info = session.read(0x22, limit=1000)
    assert info.data == contents[:122]
    assert info.complete is False
    assert info.chunks == [(0, 64), (0, 64)]
    assert device.writes == packets(device, [CLOSE_1, open_(0x22), LENGTH_1] + [READ_1] * 3 + [CLOSE_1])
    assert info.close_status == 0


@pytest.mark.parametrize("late_chunk", [0, 1])
def test_a_chunk_reply_delayed_past_the_time_out_ends_the_read(late_chunk):
    # The late reply arrives during the close; it is never taken as the next chunk.
    contents = bytes(range(200))
    session, device, _ = in_software(resources={0x22: contents})
    device.delay_reply(READ, after=late_chunk)
    info = session.read(0x22, limit=1000)
    assert info.data == contents[:61 * late_chunk]
    assert info.complete is False
    assert device.writes == packets(device, [CLOSE_1, open_(0x22), LENGTH_1] + [READ_1] * (late_chunk + 1) + [CLOSE_1])
    assert info.close_status == 0


@pytest.mark.parametrize("size", [1, 60, 61, 62, 305, 306])
def test_read_request_cap(size):
    # The device keeps answering past the end; no read is sent once the length is reached.
    session, device, _ = in_software(resources={0x22: bytes(size)})
    info = session.read(0x22, limit=1000)
    reads = device.writes.count(packets(device, [READ_1])[0])
    assert reads == math.ceil(size / 61)
    assert info.complete is True and len(info.data) == size


def test_chunks_record_status_and_size_only():
    session, device, _ = in_software(resources={0x22: bytes(range(150))})
    info = session.read(0x22, limit=1000)
    assert info.chunks == [(0, 64), (0, 64), (0, 64)]
    for chunk in info.chunks:
        assert type(chunk) is tuple and len(chunk) == 2
        assert all(type(value) is int for value in chunk)


def test_keyboard_interrupt_during_a_read_is_not_swallowed():
    session, device, _ = in_software(resources={0x22: bytes(300)})
    device.interrupt_on_read(8)                           # during the reads of the contents
    with pytest.raises(KeyboardInterrupt):
        session.read(0x22, limit=1000)


def test_resource_info_defaults():
    info = ResourceInfo(0x22)
    assert (info.open_status, info.length_reply, info.length, info.close_status, info.data) == (None,) * 5
    assert info.complete is False and info.chunks == [] and info.note == ""


def test_every_packet_written_passed_the_guard():
    resources = {0x22: bytes(413), 0x01: bytes(18), 0x2E: bytes(70)}
    session, device, clock = make(resources=resources)
    session.enter()
    for resource in (0x22, 0x01, 0x30):
        clock.advance(3)
        session.before_resource()
        session.probe(resource)
    device.answer_status(OPEN, 3)
    for resource in (0x22, 0x2E):
        session.before_resource()
        session.read(resource, limit=1024)
    session.leave()
    assert len(device.writes) > 30
    for packet in device.writes:
        assert len(packet) == 65 and packet[0] == 0x00
        guard.check(packet[1:])


# A control open after a second status 3 (the mouse)

def mouse(control=0x02, resources=None, interrupted=lambda: False):
    """A device in software mode that answers 3 to opening a resource it does not have."""
    clock = FakeClock()
    device = FakeDevice(report_len=64, clock=clock, mode=wb.MODE_SOFTWARE, missing_status=3,
                        resources=resources if resources is not None else {0x01: bytes(18), 0x02: bytes(40)})
    link = GuardedLink(device, in_len=65, out_len=65)
    return Session(link, clock=clock, interrupted=interrupted, control=control), device


def test_a_missing_number_is_checked_with_the_control():
    session, device = mouse()
    info = session.probe(0x40)
    assert device.writes == packets(device, [CLOSE_1, open_(0x40), CLOSE_1, open_(0x40),
                                             CLOSE_1, open_(0x02), CLOSE_1, CLOSE_1])
    assert info.open_status == 3
    assert info.control_open_status == 0
    assert info.control_close_status == 0
    assert info.length is None
    assert info.length_reply is None
    assert info.note == "not there: control 0002 opened"
    for packet in device.writes:
        guard.check(packet[1:])
    assert device.handles == {}


def test_the_control_answering_3_stops_and_names_the_mode():
    session, device = mouse(resources={0x01: bytes(18), 0x02: bytes(40), 0x40: bytes(10)})
    for _ in range(3):                                    # the open, the retry, the control
        device.answer_status(OPEN, 3)
    with pytest.raises(Stop) as stop:
        session.probe(0x40)
    assert str(stop.value) == ("an open was answered with status 3 twice, and the control open of 0002 "
                               "also with status 3 (mode reads 2)")
    assert device.writes == packets(device, [CLOSE_1, open_(0x40), CLOSE_1, open_(0x40),
                                             CLOSE_1, open_(0x02), GET_MODE])
    assert session.last_visit.control_open_status == 3
    assert session.last_visit.open_status is None


def test_the_control_answering_3_with_the_mode_unreadable_says_so():
    session, device = mouse(resources={0x01: bytes(18), 0x02: bytes(40), 0x40: bytes(10)})
    for _ in range(3):                                    # the open, the retry, the control
        device.answer_status(OPEN, 3)
    device.drop_reply(GET)
    with pytest.raises(Stop) as stop:
        session.probe(0x40)
    assert str(stop.value).endswith("(mode reads unreadable)")
    assert device.writes == packets(device, [CLOSE_1, open_(0x40), CLOSE_1, open_(0x40),
                                             CLOSE_1, open_(0x02), GET_MODE])


def test_a_fall_back_between_the_retry_and_the_control_stops_without_reentry():
    session, device = mouse()
    device.fall_back_after(4)                             # hardware mode once the retry is answered
    with pytest.raises(Stop) as stop:
        session.probe(0x40)
    assert "mode reads 1" in str(stop.value)
    assert device.writes == packets(device, [CLOSE_1, open_(0x40), CLOSE_1, open_(0x40),
                                             CLOSE_1, open_(0x02), GET_MODE])
    assert not any(packet[1:3] == bytes([0x08, 0x01]) for packet in device.writes)


@pytest.mark.parametrize("misbehave, ending, control_open, control_close", [
    (lambda d: d.drop_reply(OPEN, after=2), "control open of 0002 got no reply", None, None),
    (lambda d: d.answer_status(OPEN, 1, after=2), "was answered with status 1", 1, None),
    (lambda d: d.answer_status(CLOSE, 4, after=3),
     "the close after the control open of 0002 was answered with status 4", 0, 4),
    (lambda d: d.drop_reply(CLOSE, after=3), "the close after the control open of 0002 got no reply", 0, None),
])
def test_control_failures_stop(misbehave, ending, control_open, control_close):
    session, device = mouse()
    misbehave(device)
    with pytest.raises(Stop) as stop:
        session.probe(0x40)
    assert str(stop.value).endswith(ending)
    assert session.last_visit.control_open_status == control_open
    assert session.last_visit.control_close_status == control_close
    assert session.last_visit.open_status is None
    if ending == "control open of 0002 got no reply":
        assert device.writes == packets(device, [CLOSE_1, open_(0x40), CLOSE_1, open_(0x40),
                                                 CLOSE_1, open_(0x02)])


def test_no_control_for_the_control_resource_itself():
    session, device = mouse(control=0x02)
    device.answer_status(OPEN, 3)
    device.answer_status(OPEN, 3)
    with pytest.raises(Stop) as stop:
        session.probe(0x02)
    assert str(stop.value) == "an open was answered with status 3 twice"
    assert device.writes == packets(device, [CLOSE_1, open_(0x02), CLOSE_1, open_(0x02)])


def test_without_a_control_a_missing_3_stops_as_today():
    session, device = mouse(control=None)
    with pytest.raises(Stop) as stop:
        session.probe(0x40)
    assert str(stop.value) == "an open was answered with status 3 twice"
    assert device.writes == packets(device, [CLOSE_1, open_(0x40), CLOSE_1, open_(0x40)])


def test_ctrl_c_before_the_control_open_sends_no_control():
    holder = {}
    session, device = mouse(interrupted=lambda: len(holder["device"].writes) >= 5)
    holder["device"] = device
    with pytest.raises(Stop) as stop:
        session.probe(0x40)
    assert str(stop.value) == "interrupted"
    assert device.writes == packets(device, [CLOSE_1, open_(0x40), CLOSE_1, open_(0x40), CLOSE_1])


def test_ctrl_c_while_the_control_holds_handle_1_stops_before_its_close():
    holder = {}
    session, device = mouse(interrupted=lambda: len(holder["device"].writes) >= 6)   # the control open is the 6th
    holder["device"] = device
    with pytest.raises(Stop) as stop:
        session.probe(0x40)
    assert str(stop.value) == "interrupted"
    assert device.writes == packets(device, [CLOSE_1, open_(0x40), CLOSE_1, open_(0x40), CLOSE_1, open_(0x02)])
    info = session.last_visit
    assert info.control_open_status == 0
    assert info.control_close_status is None
    assert info.open_status is None


def _status_of(device, payload):
    """Write one packet straight to the model and return the status of its reply."""
    device.write(packets(device, [payload])[0])
    return device.read(64, REPLY_TIMEOUT_MS)[2]


def test_stuck_from_answers_3_to_every_open():
    device = FakeDevice(mode=wb.MODE_SOFTWARE, resources={0x01: bytes(18), 0x02: bytes(40)})
    device.stuck_from(2)
    assert _status_of(device, open_(0x02)) == 0
    assert _status_of(device, CLOSE_1) == 0
    assert _status_of(device, open_(0x02)) == 3
    assert _status_of(device, open_(0x01)) == 3
    assert _status_of(device, CLOSE_1) == 0
    assert _status_of(device, open_(0x02)) == 3
    assert _status_of(device, open_(0x01)) == 3
    device.mode = wb.MODE_HARDWARE
    assert _status_of(device, open_(0x02)) == 3
    assert device.handles == {}


def test_stuck_from_counts_an_open_taken_by_answer_status():
    device = FakeDevice(mode=wb.MODE_SOFTWARE, resources={0x02: bytes(40)})
    device.stuck_from(2)
    device.answer_status(OPEN, 5)
    assert _status_of(device, open_(0x02)) == 5           # taken by answer_status, still the 1st open
    assert _status_of(device, open_(0x02)) == 3           # the 2nd open: stuck
    assert device.handles == {}


def test_missing_status_defaults_to_1():
    device = FakeDevice(mode=wb.MODE_SOFTWARE)
    assert _status_of(device, open_(0x40)) == 1


def test_last_visit_is_the_record_being_filled():
    session, device = mouse()
    assert session.last_visit is None
    info = session.read(0x01, 100)
    assert session.last_visit is info
    assert info.complete is True


def test_bytes_received_are_in_the_record_when_a_stop_comes_between_chunks():
    holder = {}

    def read_written():
        return any(packet[1:4] == bytes(READ_1) for packet in holder["device"].writes)

    session, device = mouse(control=None, resources={0x30: bytes(range(150))}, interrupted=read_written)
    holder["device"] = device
    with pytest.raises(Stop) as stop:
        session.read(0x30, 1000)
    assert str(stop.value) == "interrupted"
    info = session.last_visit
    assert info.data == bytes(range(61))
    assert info.complete is False
    assert info.open_status == 0
    assert info.length == 150


def test_resource_info_control_fields_come_last_and_default_to_none():
    info = ResourceInfo(0x22)
    assert (info.control_open_status, info.control_close_status) == (None, None)
    names = [f.name for f in dataclasses.fields(ResourceInfo)]
    assert names[-2:] == ["control_open_status", "control_close_status"]
