"""The store trial's sequences against the model of the keyboard, with the real session and guard."""
import pytest

from leanrgbcontrol import wire_bragi as wb
from leanrgbcontrol.onboard.session import ResourceInfo, Session
from leanrgbcontrol.storetrial import steps
from leanrgbcontrol.storetrial.images import (FACTORY_IMAGE, FILE_EFFECT, FILE_LAYERS, LAYER_LIST, classify,
                                           static_image)
from tests.onboard_fake import CLOSE, GET, LENGTH, OPEN, PING, READ, SET
from tests.storetrial_fake import WRITE, TrialDevice

GET_FIRMWARE = [0x08, 0x02, 0x13, 0x00]
GET_MODE = [0x08, 0x02, 0x03, 0x00]
CLOSE_0 = [0x08, 0x05, 0x01, 0x00]
CLOSE_1 = [0x08, 0x05, 0x01, 0x01]
CLOSE_2 = [0x08, 0x05, 0x01, 0x02]
SET_SOFTWARE = [0x08, 0x01, 0x03, 0x00, 0x02, 0x00, 0x00]
SET_HARDWARE = [0x08, 0x01, 0x03, 0x00, 0x01, 0x00, 0x00]
LENGTH_1 = [0x08, 0x09, 0x01]
READ_1 = [0x08, 0x08, 0x01]
ENTER = [GET_MODE, CLOSE_0, CLOSE_1, CLOSE_2, SET_SOFTWARE, GET_MODE]
LEAVE = [CLOSE_0, CLOSE_1, CLOSE_2, SET_HARDWARE, GET_MODE]


def open_file(resource):
    return [0x08, 0x0D, 0x01, resource & 0xFF, resource >> 8]


def file_read(resource):
    """The packets of one file read: the mode check, then close, open, length, read, close."""
    return [GET_MODE, CLOSE_1, open_file(resource), LENGTH_1, READ_1, CLOSE_1]


def make(device=None, *, interrupted=lambda: False):
    device = device if device is not None else TrialDevice()
    link = device.make_link(None)
    switch = steps.StopSwitch(interrupted)
    return Session(link, clock=device.clock, interrupted=switch), device


def stripped(packet):
    return list(bytes(packet).rstrip(b"\x00"))


def payloads(device):
    """What was written, as the bytes after the report id with trailing zeros removed."""
    return [stripped(packet[1:]) for packet in device.writes]


def commands(device):
    return [packet[2] for packet in device.writes]


def tail_is_leave(device):
    return payloads(device)[-len(LEAVE):] == [stripped(p) for p in LEAVE]


def opened(device):
    return [packet[4] | (packet[5] << 8) for packet in device.writes if packet[1:3] == bytes([0x08, OPEN])]


def test_check_on_a_factory_keyboard():
    session, device = make()
    result = steps.run_check(session, clock=device.clock)
    assert result.command == "check"
    assert result.stopped is None
    assert result.layers.data == LAYER_LIST
    assert result.before.data == FACTORY_IMAGE
    assert result.before.first.length_reply[3:9] == steps.EFFECT_LENGTH_REPLY
    assert result.firmware_reply[3:7] == steps.FIRMWARE_VALUE
    assert result.mode_before == wb.MODE_HARDWARE
    assert result.mode_after == wb.MODE_HARDWARE and device.mode == wb.MODE_HARDWARE
    assert result.leave_unanswered == 0
    expected = [GET_FIRMWARE] + ENTER
    for resource in (FILE_LAYERS, FILE_LAYERS, FILE_EFFECT, FILE_EFFECT):
        expected += file_read(resource)
    expected += LEAVE
    assert payloads(device) == [stripped(p) for p in expected]
    assert WRITE not in commands(device) and device.writes_taken == 0


def test_check_reports_a_static_keyboard():
    colour = (0, 0x4D, 0xFF)
    device = TrialDevice(resources={FILE_LAYERS: LAYER_LIST, FILE_EFFECT: static_image(colour)})
    session, _ = make(device)
    result = steps.run_check(session, clock=device.clock)
    assert result.stopped is None
    assert classify(result.before.data) == ("static", colour)


def wrong_value(device):
    device.firmware = bytes.fromhex("050D5200")


def status_5(device):
    device.firmware_status = 5


def no_reply(device):
    device.drop_reply(GET)


@pytest.mark.parametrize("misbehave", [wrong_value, status_5, no_reply])
def test_wrong_firmware_sends_nothing_else(misbehave):
    session, device = make()
    misbehave(device)
    result = steps.run_check(session, clock=device.clock)
    assert payloads(device) == [stripped(GET_FIRMWARE)]
    assert "firmware" in result.stopped
    assert result.leave_unanswered is None
    assert result.layers is None and result.before is None


def test_firmware_status_given_by_a_misbehaviour_is_judged_too():
    session, device = make()
    device.answer_status(GET, 3)
    result = steps.run_check(session, clock=device.clock)
    assert payloads(device) == [stripped(GET_FIRMWARE)]
    assert "firmware" in result.stopped


def test_unreadable_mode_sends_nothing_else():
    session, device = make()
    device.drop_reply(GET, after=1)              # the firmware read is answered, the mode read is not
    result = steps.run_check(session, clock=device.clock)
    assert payloads(device) == [stripped(GET_FIRMWARE), stripped(GET_MODE)]
    assert result.stopped is not None
    assert result.leave_unanswered is None and result.mode_after is None


def test_copies_that_differ_give_no_data():
    session, device = make()
    device.change_at_open(FILE_EFFECT, static_image((1, 2, 3)), 2)
    result = steps.run_check(session, clock=device.clock)
    assert result.stopped is None
    assert result.before.first.data == FACTORY_IMAGE
    assert result.before.second.data == static_image((1, 2, 3))
    assert result.before.data is None
    assert result.layers.data == LAYER_LIST


def test_no_reply_to_an_open_stops_and_leaves():
    session, device = make()
    device.drop_reply(OPEN)
    result = steps.run_check(session, clock=device.clock)
    assert result.stopped is not None and "open" in result.stopped
    assert tail_is_leave(device)
    assert result.leave_unanswered == 0
    assert device.mode == wb.MODE_HARDWARE and result.mode_after == wb.MODE_HARDWARE
    assert opened(device) == [FILE_LAYERS]


@pytest.mark.parametrize("what, where, after", [
    ("the length request", LENGTH, 0),
    ("a read", READ, 0),
    ("the close", CLOSE, 4),                     # entering closes 0 to 2; the file read closes 1 before its open
])
def test_no_reply_inside_a_file_read_stops_and_leaves(what, where, after):
    session, device = make()
    device.drop_reply(where, after=after)
    result = steps.run_check(session, clock=device.clock)
    assert result.stopped is not None and what in result.stopped
    assert tail_is_leave(device)
    assert device.mode == wb.MODE_HARDWARE


MISBEHAVIOURS = [
    (kind, command, after)
    for kind in ("drop", "cut", "status")
    for command in (GET, SET, CLOSE, OPEN, LENGTH, READ, PING)
    for after in (0, 1, 3, 6)
]


@pytest.mark.parametrize("kind, command, after", MISBEHAVIOURS)
def test_check_sends_no_write_under_any_misbehaviour(kind, command, after):
    session, device = make()
    if kind == "drop":
        device.drop_reply(command, after=after)
    elif kind == "cut":
        device.cut_reply(command, 4, after=after)
    else:
        device.answer_status(command, 3, after=after)
    result = steps.run_check(session, clock=device.clock)
    assert WRITE not in commands(device)
    assert device.writes_taken == 0
    assert "refused" not in (result.stopped or "")      # no write was even tried
    assert result.write_handed is False and result.sent is None


def test_run_limit():
    session, device = make()

    def clock():
        return 301.0 if opened(device).count(FILE_LAYERS) >= 2 else 0.0

    result = steps.run_check(session, clock=clock)
    assert result.stopped is not None and "5 minutes" in result.stopped
    assert FILE_EFFECT not in opened(device)
    assert result.layers.data == LAYER_LIST
    assert tail_is_leave(device)
    assert result.leave_unanswered == 0


def test_ctrl_c_before_the_first_file_stops_and_leaves():
    device = TrialDevice()
    session, _ = make(device, interrupted=lambda: len(device.writes) >= 7)   # firmware, then entering
    result = steps.run_check(session, clock=device.clock)
    assert result.stopped == "interrupted"
    assert tail_is_leave(device)
    assert opened(device) == []


def test_stop_switch():
    switch = steps.StopSwitch(lambda: True)
    assert switch() is True
    switch.hold()
    assert switch() is False


def test_file_read_data_needs_two_complete_equal_copies():
    whole = ResourceInfo(FILE_EFFECT, data=FACTORY_IMAGE, complete=True)
    part = ResourceInfo(FILE_EFFECT, data=FACTORY_IMAGE[:10], complete=False)
    assert steps.FileRead(FILE_EFFECT, whole, whole).data == FACTORY_IMAGE
    assert steps.FileRead(FILE_EFFECT, whole, None).data is None
    assert steps.FileRead(FILE_EFFECT, whole, part).data is None
    assert steps.FileRead(FILE_EFFECT).data is None


# `store` and `restore`

TEST_COLOUR = (0xFF, 0x00, 0x00)
STATIC = static_image(TEST_COLOUR)
OTHER = static_image((0x12, 0x34, 0x56))
GARBLED = bytes(byte ^ 0x5A for byte in STATIC)
PRE_READS = 1 + len(ENTER) + 4 * len(file_read(FILE_EFFECT))     # packets before the write's preparation
STRAY = bytes([0x08, PING, 0x00])


class Trial:
    """One `store` or `restore` run against the model, with doubles for saving and sleeping.

    `interrupted(device)` is the Ctrl+C flag; `on_save(device)` runs when `save_before` is
    called, which is after the pre-reads and before the write's preparation.
    """

    def __init__(self, command="store", *, device=None, rgb=TEST_COLOUR, interrupted=None):
        self.device = device if device is not None else TrialDevice()
        self.command = command
        self.rgb = rgb
        self.image = static_image(rgb) if command == "store" else FACTORY_IMAGE
        self.link = self.device.make_link(self.image)
        flag = interrupted or (lambda device: False)
        self.switch = steps.StopSwitch(lambda: flag(self.device))
        self.session = Session(self.link, clock=self.device.clock, interrupted=self.switch)
        self.saved = []              # (data, packets written when it was called)
        self.sleeps = []
        self.on_save = None
        self.save_error = None
        self.handed = []             # the packets written each time `on_handed` was called
        self.handed_error = None

    def on_handed(self):
        self.handed.append(list(self.device.writes))
        if self.handed_error is not None:
            raise self.handed_error

    def save_before(self, data):
        self.saved.append((data, len(self.device.writes)))
        if self.on_save is not None:
            self.on_save(self.device)
        if self.save_error is not None:
            raise self.save_error

    def sleep(self, seconds):
        self.sleeps.append(seconds)
        self.device.clock.advance(seconds)

    def run(self, *, accept_length=None, clock=None):
        clock = clock if clock is not None else self.device.clock
        if self.command == "store":
            return steps.run_store(self.session, self.link, self.switch, self.rgb,
                                   save_before=self.save_before, clock=clock, sleep=self.sleep,
                                   on_handed=self.on_handed)
        return steps.run_restore(self.session, self.link, self.switch, accept_length=accept_length,
                                 save_before=self.save_before, clock=clock, sleep=self.sleep,
                                 on_handed=self.on_handed)


def write_packet(image):
    return stripped(steps.WRITE_PREFIX + image)


def after_write(device):
    """The payloads written after the write packet."""
    sent = payloads(device)
    if WRITE not in commands(device):
        return []
    return sent[commands(device).index(WRITE) + 1:]


def pings(packets):
    return [p for p in packets if p == [0x08, PING]]


@pytest.mark.parametrize("before, status, after, outcome", [
    (FACTORY_IMAGE, 0, STATIC, steps.STORED),
    (FACTORY_IMAGE, 3, STATIC, steps.STORED_UNCONFIRMED),
    (FACTORY_IMAGE, None, STATIC, steps.STORED_UNCONFIRMED),
    (FACTORY_IMAGE, 3, FACTORY_IMAGE, steps.REFUSED),
    (FACTORY_IMAGE, 0, FACTORY_IMAGE, steps.NOT_STORED),
    (FACTORY_IMAGE, None, FACTORY_IMAGE, steps.NOT_STORED),
    (FACTORY_IMAGE, 0, GARBLED, steps.CHANGED),
    (FACTORY_IMAGE, 0, STATIC[:135], steps.CHANGED),
    (FACTORY_IMAGE, 0, None, steps.NOT_VERIFIED),
    (None, 3, GARBLED, steps.CHANGED),
    (FACTORY_IMAGE, 0, OTHER, steps.CHANGED),
])
def test_classify_outcome(before, status, after, outcome):
    assert steps.classify_outcome(STATIC, before, status, after) == outcome


def test_store_on_a_factory_keyboard():
    trial = Trial()
    device = trial.device
    result = trial.run()
    assert result.stopped is None
    assert result.outcome == steps.STORED
    assert result.write_handed is True and result.write_status == 0
    assert result.sent == STATIC and result.colour == TEST_COLOUR
    assert device.resources[FILE_EFFECT] == STATIC
    assert device.writes_taken == 1
    assert len(trial.saved) == 1
    data, written = trial.saved[0]
    assert data == FACTORY_IMAGE
    assert WRITE not in commands(device)[:written]
    assert result.effect_length_reply[3:9] == steps.EFFECT_LENGTH_REPLY
    assert result.after.data == STATIC
    expected = [GET_FIRMWARE] + ENTER
    for resource in (FILE_LAYERS, FILE_LAYERS, FILE_EFFECT, FILE_EFFECT):
        expected += file_read(resource)
    expected = [stripped(p) for p in expected]
    expected += [stripped(CLOSE_1), stripped(open_file(FILE_EFFECT)), stripped(LENGTH_1), write_packet(STATIC),
                 stripped(CLOSE_1)]
    expected += [stripped(p) for p in file_read(FILE_EFFECT) * 2 + LEAVE]
    assert payloads(device) == expected
    assert result.mode_after == wb.MODE_HARDWARE and device.mode == wb.MODE_HARDWARE
    assert result.leave_unanswered == 0
    assert trial.sleeps == []


def test_restore_on_a_static_keyboard():
    device = TrialDevice(resources={FILE_LAYERS: LAYER_LIST, FILE_EFFECT: STATIC})
    trial = Trial("restore", device=device)
    result = trial.run()
    assert result.stopped is None
    assert result.outcome == steps.STORED
    assert device.resources[FILE_EFFECT] == FACTORY_IMAGE
    assert trial.saved[0][0] == STATIC
    assert commands(device).count(WRITE) == 1
    assert tail_is_leave(device)


def test_store_over_another_static_colour():
    device = TrialDevice(resources={FILE_LAYERS: LAYER_LIST, FILE_EFFECT: OTHER})
    result = Trial(device=device).run()
    assert result.outcome == steps.STORED
    assert device.resources[FILE_EFFECT] == STATIC


@pytest.mark.parametrize("command, holds", [("store", STATIC), ("restore", FACTORY_IMAGE)])
def test_already_equal_writes_nothing(command, holds):
    device = TrialDevice(resources={FILE_LAYERS: LAYER_LIST, FILE_EFFECT: holds})
    trial = Trial(command, device=device)
    result = trial.run()
    assert result.already_equal is True
    assert result.stopped is None
    assert device.writes_taken == 0 and WRITE not in commands(device)
    assert result.write_handed is False and result.outcome is None
    assert trial.saved[0][0] == holds
    assert payloads(device)[PRE_READS:] == [stripped(p) for p in LEAVE]
    assert trial.handed == []


def refused(trial):
    trial.device.answer_status(WRITE, 3)


def ignored(trial):
    trial.device.write_effect = "ignore"


def garbled(trial):
    trial.device.write_effect = "garble"


def write_unanswered(trial):
    trial.device.drop_reply(WRITE)


def write_and_pings_unanswered(trial):
    trial.device.drop_reply(WRITE)
    for _ in range(steps.PINGS_AFTER_SILENT_WRITE):
        trial.device.drop_reply(PING)


def read_back_refused(trial):
    trial.on_save = lambda device: device.refuse_read(FILE_EFFECT, 9)


def late_write_reply(trial):
    trial.device.delay_reply(WRITE)


def hid_write_fails(trial):
    trial.device.fail_write(WRITE)


def falls_back_after_the_length(trial):
    trial.on_save = lambda device: device.fall_back_after(3)       # close 1, open 6D62, length


OUTCOMES = [
    ("stored", None, steps.STORED),
    ("refused", refused, steps.REFUSED),
    ("ignored", ignored, steps.NOT_STORED),
    ("garbled", garbled, steps.CHANGED),
    ("write unanswered", write_unanswered, steps.STORED_UNCONFIRMED),
    ("write and pings unanswered", write_and_pings_unanswered, steps.NOT_VERIFIED),
    ("read-back refused", read_back_refused, steps.NOT_VERIFIED),
    ("late write reply", late_write_reply, steps.STORED_UNCONFIRMED),
    ("hid write fails", hid_write_fails, steps.NOT_STORED),
    ("falls back after the length", falls_back_after_the_length, steps.REFUSED),
]


@pytest.mark.parametrize("name, setup, outcome", OUTCOMES, ids=[o[0] for o in OUTCOMES])
def test_each_outcome_through_the_device(name, setup, outcome):
    trial = Trial()
    if setup is not None:
        setup(trial)
    result = trial.run()
    assert result.outcome == outcome
    assert result.write_handed is True
    assert tail_is_leave(trial.device)
    assert trial.device.mode == wb.MODE_HARDWARE
    assert_handed_once_right_after_the_write(trial)


def assert_handed_once_right_after_the_write(trial):
    """`on_handed` was called once, when the write packet was the last packet written."""
    assert len(trial.handed) == 1
    written = trial.handed[0]
    assert written and written[-1][2] == WRITE
    assert [packet[2] for packet in written].count(WRITE) == 1
    assert len(trial.device.writes) > len(written)              # the close and the rest came after


def test_on_handed_that_raises_changes_nothing():
    trial = Trial()
    trial.handed_error = RuntimeError("console gone")
    result = trial.run()
    assert result.outcome == steps.STORED
    assert result.stopped is None
    assert_handed_once_right_after_the_write(trial)
    later = after_write(trial.device)
    assert later == [stripped(p) for p in [CLOSE_1] + file_read(FILE_EFFECT) * 2 + LEAVE]


def test_on_handed_that_raises_on_a_failed_hid_write_changes_nothing():
    trial = Trial()
    hid_write_fails(trial)
    trial.handed_error = ValueError("encoding")
    result = trial.run()
    assert result.outcome == steps.NOT_STORED
    assert_handed_once_right_after_the_write(trial)
    assert trial.sleeps[0] == steps.QUIET_AFTER_SILENT_WRITE_S
    assert tail_is_leave(trial.device)


def test_on_handed_is_optional():
    trial = Trial()
    result = steps.run_store(trial.session, trial.link, trial.switch, trial.rgb, save_before=trial.save_before,
                             clock=trial.device.clock, sleep=trial.sleep)
    assert result.outcome == steps.STORED


@pytest.mark.parametrize("name, setup, outcome", OUTCOMES, ids=[o[0] for o in OUTCOMES])
@pytest.mark.parametrize("command", ["store", "restore"])
def test_the_write_is_never_sent_twice(command, name, setup, outcome):
    device = TrialDevice(resources={FILE_LAYERS: LAYER_LIST, FILE_EFFECT: STATIC if command == "restore"
                                    else FACTORY_IMAGE})
    trial = Trial(command, device=device)
    if setup is not None:
        setup(trial)
    trial.run()
    assert commands(trial.device).count(WRITE) == 1
    assert trial.device.writes_taken <= 1


def test_a_refused_write_changes_nothing():
    trial = Trial()
    refused(trial)
    result = trial.run()
    assert result.write_status == 3
    assert trial.device.resources[FILE_EFFECT] == FACTORY_IMAGE
    assert result.after.data == FACTORY_IMAGE
    assert trial.sleeps == []


def test_a_write_without_reply_waits_quietly_then_pings():
    trial = Trial()
    write_unanswered(trial)
    result = trial.run()
    assert result.write_status is None
    assert trial.sleeps == [steps.QUIET_AFTER_SILENT_WRITE_S]
    later = after_write(trial.device)
    assert later[0] == [0x08, PING]
    assert later[1] == stripped(CLOSE_1)
    assert len(pings(later)) == 1
    assert result.outcome == steps.STORED_UNCONFIRMED
    assert trial.device.resources[FILE_EFFECT] == STATIC


def test_a_write_reply_is_waited_for_5_seconds():
    trial = Trial()
    write_unanswered(trial)
    trial.run()
    assert (1024, steps.WRITE_REPLY_TIMEOUT_MS) in trial.device.reads
    assert all(timeout >= 1 for _, timeout in trial.device.reads)


def test_no_ping_answered_skips_the_close_and_the_read_back():
    trial = Trial()
    write_and_pings_unanswered(trial)
    result = trial.run()
    later = after_write(trial.device)
    assert later == [[0x08, PING]] * steps.PINGS_AFTER_SILENT_WRITE + [stripped(p) for p in LEAVE]
    assert trial.sleeps[0] == steps.QUIET_AFTER_SILENT_WRITE_S
    assert trial.sleeps[1:] == [steps.PING_EVERY_S] * (steps.PINGS_AFTER_SILENT_WRITE - 1)
    assert result.after is None
    assert result.outcome == steps.NOT_VERIFIED
    assert result.stopped is not None
    assert result.mode_after == wb.MODE_HARDWARE


def test_a_refused_read_back_is_not_verified():
    trial = Trial()
    read_back_refused(trial)
    result = trial.run()
    assert result.write_status == 0
    assert result.after.data is None
    assert result.outcome == steps.NOT_VERIFIED
    assert trial.device.resources[FILE_EFFECT] == STATIC


def test_a_late_write_reply_is_not_taken_for_a_later_request():
    trial = Trial()
    late_write_reply(trial)
    result = trial.run()
    assert result.write_status is None
    later = after_write(trial.device)
    assert later[0] == [0x08, PING]                   # answered by its own reply: no second ping
    assert later[1] == stripped(CLOSE_1)
    assert later[2:2 + 2 * len(file_read(FILE_EFFECT))] == [stripped(p) for p in file_read(FILE_EFFECT) * 2]
    assert trial.sleeps == [steps.QUIET_AFTER_SILENT_WRITE_S]
    assert result.after.data == STATIC
    assert result.outcome == steps.STORED_UNCONFIRMED


def test_input_that_keeps_arriving_means_nothing_written():
    trial = Trial()
    trial.on_save = lambda device: device.input_after(LENGTH, *[STRAY] * 20)
    result = trial.run()
    assert result.write_handed is False
    assert result.outcome is None
    assert "input kept arriving" in result.stopped
    assert trial.device.writes_taken == 0 and WRITE not in commands(trial.device)
    assert trial.device.resources[FILE_EFFECT] == FACTORY_IMAGE
    assert tail_is_leave(trial.device)
    assert trial.handed == []


def test_ctrl_c_before_the_write_writes_nothing():
    trial = Trial(interrupted=lambda device: commands(device).count(LENGTH) >= 5)
    result = trial.run()
    assert result.stopped == "interrupted"
    assert result.write_handed is False and result.outcome is None
    assert trial.device.writes_taken == 0 and WRITE not in commands(trial.device)
    assert payloads(trial.device)[PRE_READS:] == ([stripped(CLOSE_1), stripped(open_file(FILE_EFFECT)),
                                                   stripped(LENGTH_1)] + [stripped(p) for p in LEAVE])
    assert trial.handed == []


def test_ctrl_c_during_the_discard_reads_before_the_write_writes_nothing():
    seen = {}

    def interrupted(device):
        if commands(device).count(LENGTH) < 5:
            return False
        if "reads" not in seen:                         # the write routine's first look: not yet
            seen["reads"] = len(device.reads)
            return False
        return len(device.reads) > seen["reads"]        # set once a discard read has happened

    trial = Trial(interrupted=interrupted)
    result = trial.run()
    assert len(trial.device.reads) > seen["reads"]
    assert result.stopped == "interrupted"
    assert result.write_handed is False and result.outcome is None
    assert trial.device.writes_taken == 0 and WRITE not in commands(trial.device)
    assert payloads(trial.device)[PRE_READS + 3:] == [stripped(p) for p in LEAVE]
    assert trial.handed == []


def test_restore_stops_on_a_length_reply_that_cannot_be_read():
    trial = Trial("restore", device=TrialDevice(resources={FILE_LAYERS: LAYER_LIST, FILE_EFFECT: STATIC}))
    trial.on_save = lambda device: device.cut_reply(LENGTH, 5)      # status 0, no length bytes
    result = trial.run()
    assert result.stopped == "the length reply of 6D62 could not be read: nothing written"
    assert trial.device.writes_taken == 0 and WRITE not in commands(trial.device)
    assert result.write_handed is False and result.outcome is None
    assert tail_is_leave(trial.device)
    assert trial.handed == []


def test_ctrl_c_during_the_wait_still_closes_and_reads_back():
    trial = Trial(interrupted=lambda device: WRITE in commands(device))
    result = trial.run()
    assert result.outcome == steps.STORED
    assert result.stopped is None
    later = after_write(trial.device)
    assert later == [stripped(p) for p in [CLOSE_1] + file_read(FILE_EFFECT) * 2 + LEAVE]


def test_fall_back_to_hardware_mode_before_the_write():
    trial = Trial()
    falls_back_after_the_length(trial)
    result = trial.run()
    assert result.write_status == 3
    assert result.outcome == steps.REFUSED
    assert commands(trial.device).count(WRITE) == 1
    assert result.after.data == FACTORY_IMAGE


def test_hid_write_failure_on_the_write_packet():
    trial = Trial()
    hid_write_fails(trial)
    result = trial.run()
    assert result.write_handed is True
    assert result.write_status is None
    assert commands(trial.device).count(WRITE) == 1 and trial.device.writes_taken == 0
    assert trial.sleeps[0] == steps.QUIET_AFTER_SILENT_WRITE_S
    assert result.outcome == steps.NOT_STORED


def test_a_keyboard_interrupt_as_the_write_is_taken_still_reads_back():
    trial = Trial()
    trial.on_save = lambda device: device.interrupt_after_write(4)       # close 1, open, length, write
    result = trial.run()
    assert result.write_handed is True and result.write_status is None
    assert commands(trial.device).count(WRITE) == 1
    assert result.outcome == steps.STORED_UNCONFIRMED
    assert tail_is_leave(trial.device)


def test_a_keyboard_interrupt_during_the_reply_wait_still_reads_back():
    trial = Trial()
    # Reads after saving: a discard and a reply for each of close 1, open and length, one discard
    # before the write; the 8th read is the first wait for the write's reply.
    trial.on_save = lambda device: device.interrupt_on_read(8)
    result = trial.run()
    assert result.write_handed is True and result.write_status is None
    assert commands(trial.device).count(WRITE) == 1
    assert result.after.data == STATIC
    assert result.outcome == steps.STORED_UNCONFIRMED


def test_a_read_back_that_fails_after_two_equal_copies_is_not_verified():
    trial = Trial()
    # Closes after saving: before the open, after the write, then two per read-back copy.
    trial.on_save = lambda device: device.drop_reply(CLOSE, after=5)
    result = trial.run()
    assert result.after.first.data == STATIC and result.after.second.data == STATIC
    assert result.outcome == steps.NOT_VERIFIED
    assert result.stopped.startswith("read-back:")
    assert tail_is_leave(trial.device)


def test_save_before_failure_writes_nothing():
    trial = Trial()
    trial.save_error = OSError("disk full")
    result = trial.run()
    assert trial.device.writes_taken == 0 and WRITE not in commands(trial.device)
    assert result.stopped is not None and "before-6D62.bin" in result.stopped
    assert result.write_handed is False and result.outcome is None
    assert payloads(trial.device)[PRE_READS:] == [stripped(p) for p in LEAVE]
    assert trial.handed == []


def test_wrong_firmware_writes_nothing():
    for command in ("store", "restore"):
        trial = Trial(command)
        trial.device.firmware = bytes.fromhex("050D5200")
        result = trial.run()
        assert payloads(trial.device) == [stripped(GET_FIRMWARE)]
        assert "firmware" in result.stopped
        assert result.write_handed is False and result.outcome is None
        assert trial.handed == []


def other_layers_first(trial):
    trial.device.change_at_open(FILE_LAYERS, bytes.fromhex("696C01000800636D"), 1)


def other_layers_second(trial):
    trial.device.change_at_open(FILE_LAYERS, bytes.fromhex("696C01000800636D"), 2)


def unknown_content(trial):
    trial.device.resources[FILE_EFFECT] = bytes(136)


def copies_differ(trial):
    trial.device.change_at_open(FILE_EFFECT, OTHER, 2)


def pre_read_refused(trial):
    trial.device.refuse_read(FILE_EFFECT, 9)


def other_length_lead(trial):
    trial.on_save = lambda device: setattr(device, "length_lead", b"\x00\x00")


def open_answered_1(trial):
    trial.on_save = lambda device: device.answer_status(OPEN, 1)


def open_answered_3_twice(trial):
    def busy(device):
        device.answer_status(OPEN, 3)
        device.answer_status(OPEN, 3)
    trial.on_save = busy


def length_unanswered(trial):
    trial.on_save = lambda device: device.drop_reply(LENGTH)


def close_unanswered(trial):
    trial.on_save = lambda device: device.drop_reply(CLOSE)


PRECONDITIONS = [
    ("6D61 differs in the first copy", other_layers_first, ("store", "restore"),
     "file 6D61 is not the expected layer list (other content): nothing written"),
    ("6D61 differs in the second copy", other_layers_second, ("store", "restore"),
     "file 6D61 is not the expected layer list (the two copies differ): nothing written"),
    ("unknown content", unknown_content, ("store",), "unknown content in 6D62: nothing written"),
    ("copies differ", copies_differ, ("store",), "file 6D62: the two copies differ: nothing written"),
    ("pre-read refused", pre_read_refused, ("store",),
     "file 6D62: the first copy's read was answered with status 9: nothing written"),
    ("length reply leads with other bytes", other_length_lead, ("store",),
     "the length reply of 6D62 is not 08 0D 88 00 00 00: nothing written"),
    ("open answered 1", open_answered_1, ("store", "restore"),
     "the open of 6D62 for the write was answered with status 1: nothing written"),
    ("open answered 3 twice", open_answered_3_twice, ("store", "restore"),
     "the open of 6D62 for the write was answered with status 3 twice: nothing written"),
    ("no reply to the length request", length_unanswered, ("store", "restore"),
     "no reply to the length request: nothing written"),
    ("no reply to the close before the open", close_unanswered, ("store", "restore"),
     "no reply to the close of handle 1: nothing written"),
]


@pytest.mark.parametrize("command, name, setup, reason", [
    (command, name, setup, reason) for name, setup, commands_, reason in PRECONDITIONS for command in commands_
], ids=[f"{command}: {name}" for name, _, commands_, _ in PRECONDITIONS for command in commands_])
def test_preconditions_stop_before_any_write(command, name, setup, reason):
    holds = STATIC if command == "restore" else FACTORY_IMAGE      # something to write over
    trial = Trial(command, device=TrialDevice(resources={FILE_LAYERS: LAYER_LIST, FILE_EFFECT: holds}))
    setup(trial)
    result = trial.run()
    assert trial.device.writes_taken == 0 and WRITE not in commands(trial.device)
    assert result.write_handed is False and result.outcome is None
    assert result.stopped == reason
    assert tail_is_leave(trial.device)
    assert trial.device.mode == wb.MODE_HARDWARE
    assert trial.handed == []


def test_store_stops_on_a_length_reply_of_another_length():
    trial = Trial()

    def longer(device):                                # 08 0D as observed, but 140 bytes announced
        device.resources[FILE_EFFECT] = FACTORY_IMAGE + bytes(4)
        device.length_lead = b"\x08\x0D"

    trial.on_save = longer
    result = trial.run()
    assert bytes(result.effect_length_reply[3:5]) == b"\x08\x0D"
    assert int.from_bytes(result.effect_length_reply[5:9], "little") == 140
    assert result.stopped == "the length reply of 6D62 is not 08 0D 88 00 00 00: nothing written"
    assert trial.device.writes_taken == 0 and WRITE not in commands(trial.device)
    assert result.write_handed is False and result.outcome is None
    assert tail_is_leave(trial.device)
    assert trial.handed == []


def test_restore_stops_on_a_length_request_answered_with_a_non_zero_status():
    trial = Trial("restore", device=TrialDevice(resources={FILE_LAYERS: LAYER_LIST, FILE_EFFECT: STATIC}))
    trial.on_save = lambda device: device.answer_status(LENGTH, 1)
    result = trial.run()
    assert result.stopped == "the length request of 6D62 was answered with status 1: nothing written"
    assert trial.device.writes_taken == 0 and WRITE not in commands(trial.device)
    assert result.write_handed is False and result.outcome is None
    assert tail_is_leave(trial.device)
    assert trial.handed == []


def test_check_goes_on_after_a_non_zero_status():
    session, device = make()
    device.answer_status(OPEN, 1)                      # the first open of 6D61
    result = steps.run_check(session, clock=device.clock)
    assert result.stopped is None
    assert result.layers.first.open_status == 1
    assert result.layers.second.data == LAYER_LIST
    assert result.before.data == FACTORY_IMAGE
    assert tail_is_leave(device)


def test_store_on_unknown_content_names_it():
    trial = Trial()
    unknown_content(trial)
    result = trial.run()
    assert result.stopped == "unknown content in 6D62: nothing written"
    assert trial.saved[0][0] == bytes(136)


def test_open_answered_3_once_then_0_goes_on():
    trial = Trial()
    trial.on_save = lambda device: device.answer_status(OPEN, 3)
    result = trial.run()
    assert result.outcome == steps.STORED
    assert payloads(trial.device)[PRE_READS:PRE_READS + 6] == [
        stripped(CLOSE_1), stripped(open_file(FILE_EFFECT)), stripped(CLOSE_1), stripped(open_file(FILE_EFFECT)),
        stripped(LENGTH_1), write_packet(STATIC)]


@pytest.mark.parametrize("command", ["store", "restore"])
def test_run_limit_before_the_write(command):
    trial = Trial(command, device=TrialDevice(resources={FILE_LAYERS: LAYER_LIST, FILE_EFFECT: OTHER}))
    device = trial.device

    def clock():
        return 301.0 if commands(device).count(LENGTH) >= 5 else 0.0

    result = trial.run(clock=clock)
    assert result.stopped is not None and "5 minutes" in result.stopped
    assert device.writes_taken == 0 and WRITE not in commands(device)
    assert payloads(device)[PRE_READS + 2] == stripped(LENGTH_1)
    assert payloads(device)[PRE_READS + 3:] == [stripped(p) for p in LEAVE]
    assert trial.handed == []


# `restore` tolerates what a restore is for.

def test_restore_goes_on_over_unknown_content():
    trial = Trial("restore")
    unknown_content(trial)
    result = trial.run()
    assert result.stopped is None
    assert result.outcome == steps.STORED
    assert trial.device.resources[FILE_EFFECT] == FACTORY_IMAGE
    assert trial.saved[0][0] == bytes(136)


def test_restore_goes_on_over_a_refused_pre_read():
    trial = Trial("restore", device=TrialDevice(resources={FILE_LAYERS: LAYER_LIST, FILE_EFFECT: STATIC}))
    trial.device.answer_status(READ, 9, after=2)       # the reads of 6D61 pass, both of 6D62 are refused
    trial.device.answer_status(READ, 9)
    result = trial.run()
    assert result.before.first.unreadable_status == 9 and result.before.second.unreadable_status == 9
    assert result.before.data is None
    assert trial.saved == []                            # nothing was read that could be saved
    assert result.outcome == steps.STORED
    assert trial.device.resources[FILE_EFFECT] == FACTORY_IMAGE


def test_restore_saves_the_second_copy_when_the_first_has_no_data():
    trial = Trial("restore", device=TrialDevice(resources={FILE_LAYERS: LAYER_LIST, FILE_EFFECT: STATIC}))
    trial.device.answer_status(READ, 9, after=2)       # the reads of 6D61 pass, the first of 6D62 is refused
    result = trial.run()
    assert result.before.first.data is None and result.before.second.data == STATIC
    assert result.before.data is None                   # the outcome still uses two complete, equal copies
    assert [data for data, _ in trial.saved] == [STATIC]
    assert WRITE not in commands(trial.device)[:trial.saved[0][1]]
    assert result.outcome == steps.STORED


def test_restore_goes_on_over_unequal_copies():
    trial = Trial("restore", device=TrialDevice(resources={FILE_LAYERS: LAYER_LIST, FILE_EFFECT: STATIC}))
    trial.device.change_at_open(FILE_EFFECT, OTHER, 2)
    result = trial.run()
    assert result.before.data is None
    assert trial.saved[0][0] == STATIC                  # the first copy
    assert result.outcome == steps.STORED


def test_restore_stops_on_a_pre_read_open_without_reply():
    trial = Trial("restore")
    unknown_content(trial)
    trial.device.drop_reply(OPEN, after=2)              # the first open of 6D62
    result = trial.run()
    assert result.stopped is not None and "no reply" in result.stopped
    assert trial.device.writes_taken == 0 and WRITE not in commands(trial.device)
    assert tail_is_leave(trial.device)


LONGER = FACTORY_IMAGE + bytes(4)


def test_restore_stops_on_another_length():
    trial = Trial("restore", device=TrialDevice(resources={FILE_LAYERS: LAYER_LIST, FILE_EFFECT: LONGER}))
    result = trial.run()
    assert "140" in result.stopped and "--accept-length" in result.stopped
    assert trial.device.writes_taken == 0 and WRITE not in commands(trial.device)
    assert result.outcome is None
    assert tail_is_leave(trial.device)
    assert trial.handed == []


def test_restore_with_accept_length_writes():
    trial = Trial("restore", device=TrialDevice(resources={FILE_LAYERS: LAYER_LIST, FILE_EFFECT: LONGER}))
    result = trial.run(accept_length=140)
    assert result.stopped is None
    assert commands(trial.device).count(WRITE) == 1
    assert trial.device.resources[FILE_EFFECT] == FACTORY_IMAGE
    assert result.outcome == steps.STORED


def test_restore_with_another_accept_length_stops():
    trial = Trial("restore", device=TrialDevice(resources={FILE_LAYERS: LAYER_LIST, FILE_EFFECT: LONGER}))
    result = trial.run(accept_length=141)
    assert "140" in result.stopped
    assert trial.device.writes_taken == 0 and WRITE not in commands(trial.device)


def test_restore_without_a_before_copy_and_a_garbled_result_is_changed():
    trial = Trial("restore", device=TrialDevice(resources={FILE_LAYERS: LAYER_LIST, FILE_EFFECT: STATIC}))
    trial.device.answer_status(READ, 9, after=2)
    trial.device.answer_status(READ, 9)
    trial.device.write_effect = "garble"
    result = trial.run()
    assert result.before.data is None
    assert result.write_status == 0
    assert result.outcome == steps.CHANGED


# The model's write path, sent to it directly (the guard is not in the way here).

def model_send(device, payload):
    """Write `payload` to the model as one output report; its reply (status in byte 2), or None."""
    device.write(bytes([0x00]) + bytes(payload) + bytes(device.out_len - 1 - len(payload)))
    reply = device.read(device.report_len, 10)
    return bytes(reply) if reply else None


def model_in_software_mode(*, open_resource=FILE_EFFECT):
    device = TrialDevice()
    device.mode = wb.MODE_SOFTWARE
    if open_resource is not None:
        assert model_send(device, open_file(open_resource))[2] == 0
    return device


def test_model_write_in_hardware_mode_is_answered_3():
    device = TrialDevice()
    assert model_send(device, write_packet(STATIC))[1:3] == bytes([WRITE, 3])
    assert device.resources[FILE_EFFECT] == FACTORY_IMAGE
    assert device.writes_taken == 1


def test_model_write_on_a_handle_that_holds_nothing_is_answered_1():
    device = model_in_software_mode(open_resource=None)
    assert model_send(device, write_packet(STATIC))[1:3] == bytes([WRITE, 1])
    assert device.resources[FILE_EFFECT] == FACTORY_IMAGE
    assert device.writes_taken == 1


@pytest.mark.parametrize("effect, holds", [("store", STATIC), ("ignore", FACTORY_IMAGE), ("garble", GARBLED)])
def test_model_write_effect(effect, holds):
    device = model_in_software_mode()
    device.write_effect = effect
    assert model_send(device, write_packet(STATIC))[1:3] == bytes([WRITE, 0])
    assert device.resources[FILE_EFFECT] == holds
    assert device.writes_taken == 1


def test_model_counts_every_write_that_reaches_it():
    device = model_in_software_mode()
    for _ in range(3):
        model_send(device, write_packet(STATIC))
    assert device.writes_taken == 3


@pytest.mark.parametrize("length", [0x87, 0x89, 0x188, 0])
def test_model_fails_the_test_on_another_length_field(length):
    device = model_in_software_mode()
    header = [0x08, WRITE, 0x01] + list(length.to_bytes(4, "little"))
    with pytest.raises(AssertionError):
        model_send(device, header + list(STATIC))
    assert device.resources[FILE_EFFECT] == FACTORY_IMAGE


def test_model_fails_the_test_on_a_write_to_another_file():
    device = model_in_software_mode(open_resource=FILE_LAYERS)
    with pytest.raises(AssertionError):
        model_send(device, write_packet(STATIC))
    assert device.resources[FILE_LAYERS] == LAYER_LIST
