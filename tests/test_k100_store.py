"""The K100 RGB AIR store sequence (run_effect) against the keyboard model: packets, outcomes, stops."""
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace

import pytest

from leanrgbcontrol import hidutil
from leanrgbcontrol import k100_effect as fx
from leanrgbcontrol import k100_store as ks
from leanrgbcontrol.k100_store import (
    ALREADY,
    CHANGED,
    COPY_NAME,
    INTENT_FACTORY,
    INTENT_READ,
    INTENT_STATIC,
    NEEDS_CONFIRMATION,
    NOT_TAKEN,
    NOT_VERIFIED,
    PING_EVERY_S,
    PINGS_AFTER_SILENT_WRITE,
    QUIET_AFTER_SILENT_WRITE_S,
    READ,
    READ_BACK_LIMIT_S,
    REFUSED,
    REJECTED,
    STORED,
    UNCONFIRMED,
    StoreResult,
    classify_outcome,
    open_effect_device,
    run_effect,
)
from leanrgbcontrol.storetrial import images as trial
from tests.k100_fake import KeyboardModel

YELLOW = (255, 255, 0)
BLUE = (0x00, 0x4D, 0xFF)
WHEN = datetime(2026, 12, 2, 13, 14, 15)
COPY_FILE = "keyboard-effect-20261202-131415.bin"
STATIC_YELLOW = trial.static_image(YELLOW)
STATIC_BLUE = trial.static_image(BLUE)
OTHER_CONTENT = bytes([0x22, 0x00, 0x05]) + trial.FACTORY_IMAGE[3:]        # factory with byte 2 = 05
UNRECOGNISED_CONTENT = trial.FACTORY_IMAGE[:50] + bytes([trial.FACTORY_IMAGE[50] ^ 0x01]) + trial.FACTORY_IMAGE[51:]

ANOTHER_PROGRAM = "another program is talking to the keyboard"
NO_ANSWER = "the keyboard did not answer"


def _hex(*forms) -> list:
    """Packets as `_payloads` gives small ones: trailing zeros removed."""
    return [bytes.fromhex(form.replace(" ", "")).rstrip(b"\x00") for form in forms]


FIRMWARE = _hex("08 02 13 00")
HAND_BACK = _hex("08 05 01 00", "08 05 01 01", "08 05 01 02", "08 01 03 00 01 00 00")
ENTER = _hex("08 02 03 00", "08 05 01 00", "08 05 01 01", "08 05 01 02", "08 01 03 00 02 00 00", "08 02 03 00")


def _read_of(lo_hi: str) -> list:
    return _hex("08 02 03 00", "08 05 01 01", "08 0D 01 " + lo_hi, "08 09 01", "08 08 01", "08 05 01 01")


READS = _read_of("61 6D") * 2 + _read_of("62 6D") * 2
OPEN_FOR_WRITE = _hex("08 05 01 01", "08 0D 01 62 6D", "08 09 01")
PING = _hex("08 12")
LEAVE = _hex("08 05 01 00", "08 05 01 01", "08 05 01 02", "08 01 03 00 01 00 00", "08 02 03 00")
BEFORE_WRITE = FIRMWARE + HAND_BACK + ENTER + READS + OPEN_FOR_WRITE      # 38 requests
READ_BACK = _hex("08 05 01 01") + _read_of("62 6D") * 2
FIRST_AFTER_EFFECT_READS = len(FIRMWARE + HAND_BACK + ENTER + READS)     # index of 2a


def _occurrence(index: int) -> tuple[int, int]:
    """(command, number of earlier requests with that command) for request `index` before the write."""
    command = BEFORE_WRITE[index][1]
    return command, sum(1 for packet in BEFORE_WRITE[:index] if packet[1] == command)


# Running the sequence.

def _payloads(model) -> list:
    """Every packet written, report id removed; small packets also without trailing zeros."""
    out = []
    for packet in model.writes:
        payload = packet[1:]
        out.append(payload if payload[1] == 0x06 else payload.rstrip(b"\x00"))
    return out


def _write_packets(model) -> list:
    return [packet for packet in model.writes if packet[2] == 0x06]


def _write_payload(image: bytes) -> bytes:
    payload = bytes.fromhex("08060188000000") + image
    return payload + bytes(1024 - len(payload))


def _guard(model):
    """Record every AssertionError of the model: run_effect would otherwise turn it into a result."""
    errors = []
    for name in ("write", "read"):
        real = getattr(model, name)

        def guarded(*args, _real=real):
            try:
                return _real(*args)
            except AssertionError as exc:
                errors.append(exc)
                raise

        setattr(model, name, guarded)
    return errors


def _run(model=None, *, folder, intent=INTENT_STATIC, rgb=None, lengths=(1025, 1025), model_errors=False,
         **options):
    model = model if model is not None else KeyboardModel()
    if intent == INTENT_STATIC and rgb is None:
        rgb = YELLOW
    errors = _guard(model)
    notes, sleeps, opened = [], [], []

    def opener(path):
        opened.append(path)
        return model, lengths[0], lengths[1]

    def sleep(seconds):
        sleeps.append(seconds)
        model.clock.advance(seconds)

    options.setdefault("opener", opener)
    result = run_effect(b"\\\\?\\hid#keyboard", intent=intent, rgb=rgb, copy_folder=folder,
                        note=lambda: notes.append(model.clock()), clock=model.clock, sleep=sleep,
                        now=lambda: WHEN, **options)
    if not model_errors:
        assert errors == []
    assert len(_write_packets(model)) <= 1
    assert isinstance(result, StoreResult)
    return SimpleNamespace(model=model, result=result, notes=notes, sleeps=sleeps, opened=opened,
                           payloads=_payloads(model), folder=folder)


def _refused_with_nothing_written(run, reason):
    result = run.result
    assert result.verdict == REFUSED
    assert result.reason == reason
    assert result.written is False
    assert result.first_sent is True
    assert _write_packets(run.model) == []
    assert run.model.writes_taken == 0
    assert run.payloads[0] == FIRMWARE[0]
    assert run.payloads[-len(LEAVE):] == LEAVE
    assert run.model.closed is True


# Every case of this file, by name; test_never_two_writes runs all of them.

SCENARIOS = {}


def scenario(name):
    def register(function):
        SCENARIOS[name] = function
        return function
    return register


def _model(**files) -> KeyboardModel:
    model = KeyboardModel()
    if "effect" in files:
        model.set_file(fx.FILE_EFFECT, files["effect"])
    if "layers" in files:
        model.set_file(fx.FILE_LAYERS, files["layers"])
    return model


@scenario("store")
def _store(folder):
    return _run(folder=folder)


@scenario("store-from-software-mode")
def _store_from_software(folder):
    model = KeyboardModel(mode=2)
    model.handles[0] = [0x22, 0]
    return _run(model, folder=folder)


@scenario("factory")
def _factory(folder):
    return _run(_model(effect=STATIC_BLUE), folder=folder, intent=INTENT_FACTORY)


for _name, _content in (("static", STATIC_BLUE), ("factory", trial.FACTORY_IMAGE), ("other", OTHER_CONTENT),
                        ("unrecognised", UNRECOGNISED_CONTENT)):
    SCENARIOS[f"read-{_name}"] = (lambda content: lambda folder: _run(_model(effect=content), folder=folder,
                                                                       intent=INTENT_READ))(_content)


@scenario("already-static")
def _already_static(folder):
    return _run(_model(effect=STATIC_YELLOW), folder=folder)


@scenario("already-factory")
def _already_factory(folder):
    return _run(folder=folder, intent=INTENT_FACTORY)


def _with(arrange):
    def build(folder):
        model = KeyboardModel()
        arrange(model)
        return _run(model, folder=folder)
    return build


SCENARIOS["write-status-3"] = _with(lambda m: m.answer_status(0x06, 3))
SCENARIOS["write-ignored"] = _with(lambda m: setattr(m, "write_effect", "ignore"))
SCENARIOS["write-garbled"] = _with(lambda m: setattr(m, "write_effect", "garble"))
SCENARIOS["write-swapped"] = _with(lambda m: setattr(m, "write_effect", "swap"))
SCENARIOS["write-reply-dropped"] = _with(lambda m: m.drop_reply(0x06))
SCENARIOS["write-reply-and-first-ping-dropped"] = _with(lambda m: (m.drop_reply(0x06), m.drop_reply(0x12)))
SCENARIOS["write-reply-and-all-pings-dropped"] = _with(
    lambda m: (m.drop_reply(0x06), m.drop_reply(0x12), m.drop_reply(0x12), m.drop_reply(0x12)))
SCENARIOS["write-hid-failed"] = _with(lambda m: m.fail_write(0x06))
SCENARIOS["write-hid-failed-ignored"] = _with(lambda m: (m.fail_write(0x06), setattr(m, "write_effect", "ignore")))
SCENARIOS["read-back-status-9"] = _with(lambda m: m.answer_status(0x08, 9, after=4))
SCENARIOS["read-back-open-status-9"] = _with(lambda m: m.answer_status(0x0D, 9, after=5))
SCENARIOS["read-back-reply-dropped"] = _with(lambda m: m.drop_reply(0x08, after=4))
SCENARIOS["read-back-copies-differ"] = _with(
    lambda m: m.answer_data(0x08, STATIC_BLUE, after=5))
SCENARIOS["foreign-write-reply"] = _with(lambda m: m.foreign_reply_before(0x06))
SCENARIOS["duplicate-write-reply"] = _with(lambda m: m.duplicate_reply_before(0x06))
SCENARIOS["foreign-in-read-back"] = _with(lambda m: m.foreign_reply_before(0x08, after=4))
SCENARIOS["duplicate-in-read-back"] = _with(lambda m: m.duplicate_reply_before(0x09, after=5))
SCENARIOS["foreign-to-a-ping"] = _with(lambda m: (m.drop_reply(0x06), m.foreign_reply_before(0x12)))


def _after_write_packet(model, action):
    """Run `action(model)` right after the 06 packet is written."""
    state = {"armed": False}
    real_read = model.read

    def on_write(packet):
        if packet[2] == 0x06:
            state["armed"] = True

    def read(size, timeout_ms):
        if state["armed"]:
            state["armed"] = False
            action(model)
        return real_read(size, timeout_ms)

    model.on_write = on_write
    model.read = read


def _raise_os_error(model):
    raise OSError("the device went away")


SCENARIOS["error-after-hand-over"] = _with(lambda m: _after_write_packet(m, _raise_os_error))


@scenario("stop-flag-after-hand-over")
def _stop_after_hand_over(folder):
    model = KeyboardModel()
    return _run(model, folder=folder, should_stop=lambda: model.writes_taken > 0)


# Other effect.

@scenario("other-no-hash")
def _other_no_hash(folder):
    return _run(_model(effect=OTHER_CONTENT), folder=folder)


@scenario("other-matching-hash")
def _other_matching(folder):
    model = _model(effect=OTHER_CONTENT)
    seen = []
    model.on_write = lambda packet: seen.append(
        (folder / COPY_FILE).is_file() and (folder / COPY_FILE).read_bytes() == OTHER_CONTENT) \
        if packet[2] == 0x06 else None
    run = _run(model, folder=folder, replace_sha256=fx.sha256_hex(OTHER_CONTENT))
    run.copy_before_write = seen
    return run


@scenario("other-matching-hash-factory")
def _other_matching_factory(folder):
    return _run(_model(effect=OTHER_CONTENT), folder=folder, intent=INTENT_FACTORY,
                replace_sha256=fx.sha256_hex(OTHER_CONTENT))


@scenario("other-mismatching-hash")
def _other_mismatching(folder):
    return _run(_model(effect=OTHER_CONTENT), folder=folder, replace_sha256=fx.sha256_hex(trial.FACTORY_IMAGE))


@scenario("other-copy-folder-is-a-file")
def _other_folder_is_file(folder):
    not_a_folder = folder / "a-file"
    not_a_folder.write_bytes(b"x")
    run = _run(_model(effect=OTHER_CONTENT), folder=not_a_folder, replace_sha256=fx.sha256_hex(OTHER_CONTENT))
    run.folder = folder
    return run


@scenario("other-copy-folder-not-yet-there")
def _other_folder_not_yet_there(folder):
    run = _run(_model(effect=OTHER_CONTENT), folder=folder / "new" / "LeanRGBControl",
               replace_sha256=fx.sha256_hex(OTHER_CONTENT))
    run.folder = folder
    return run


@scenario("other-copy-folder-under-a-file")
def _other_folder_under_a_file(folder):
    (folder / "a-file").write_bytes(b"x")
    run = _run(_model(effect=OTHER_CONTENT), folder=folder / "a-file" / "LeanRGBControl",
               replace_sha256=fx.sha256_hex(OTHER_CONTENT))
    run.folder = folder
    return run


@scenario("other-copy-exists")
def _other_copy_exists(folder):
    (folder / COPY_FILE).write_bytes(b"earlier")
    return _run(_model(effect=OTHER_CONTENT), folder=folder, replace_sha256=fx.sha256_hex(OTHER_CONTENT))


# Refusals before the write.

@scenario("firmware-5.13.82")
def _firmware(folder):
    model = KeyboardModel()
    model.firmware = bytes.fromhex("050D5200")
    return _run(model, folder=folder)


SCENARIOS["layers-different"] = lambda folder: _run(_model(layers=bytes.fromhex("696C01000800636D")), folder=folder)
SCENARIOS["effect-unrecognised"] = lambda folder: _run(_model(effect=UNRECOGNISED_CONTENT), folder=folder)
SCENARIOS["effect-unrecognised-factory"] = lambda folder: _run(_model(effect=UNRECOGNISED_CONTENT), folder=folder,
                                                               intent=INTENT_FACTORY)


@scenario("effect-missing")
def _effect_missing(folder):
    model = KeyboardModel()
    del model.files[fx.FILE_EFFECT]
    return _run(model, folder=folder)


SCENARIOS["open-status-3-twice"] = _with(lambda m: (m.answer_status(0x0D, 3), m.answer_status(0x0D, 3)))
SCENARIOS["open-status-3-once"] = _with(lambda m: m.answer_status(0x0D, 3))
SCENARIOS["effect-length-137"] = _with(lambda m: m.answer_data(0x09, bytes.fromhex("090D89000000"), after=2))
SCENARIOS["length-reply-2c-137"] = _with(lambda m: m.answer_data(0x09, bytes.fromhex("080D89000000"), after=4))
SCENARIOS["layers-read-status-5"] = _with(lambda m: m.answer_status(0x08, 5))
SCENARIOS["layers-length-status-5"] = _with(lambda m: m.answer_status(0x09, 5))
SCENARIOS["effect-copies-differ"] = _with(lambda m: m.answer_data(0x08, STATIC_BLUE, after=3))
SCENARIOS["layers-incomplete"] = _with(lambda m: m.answer_data(0x09, bytes.fromhex("080D01100000")))   # 4097: not read
SCENARIOS["mode-not-software"] = _with(lambda m: m.answer_data(0x02, bytes.fromhex("0100"), after=3))

for _index in range(len(BEFORE_WRITE)):
    _command, _after = _occurrence(_index)
    SCENARIOS[f"drop-{_index:02d}"] = _with(lambda m, c=_command, a=_after: m.drop_reply(c, after=a))
    SCENARIOS[f"foreign-{_index:02d}"] = _with(lambda m, c=_command, a=_after: m.foreign_reply_before(c, after=a))
    SCENARIOS[f"duplicate-{_index:02d}"] = _with(
        lambda m, c=_command, a=_after: m.duplicate_reply_before(c, after=a))


def _queue_at(index):
    def arrange(model):
        def on_write(packet):
            if len(model.writes) == index:
                model.queue_input(bytes.fromhex("00FF00"))
        model.on_write = on_write
    return arrange


for _index in range(len(BEFORE_WRITE)):
    SCENARIOS[f"queued-{_index:02d}"] = _with(_queue_at(_index))


@scenario("stop-flag-at-second-effect-read")
def _stop_at_second_effect_read(folder):
    model = KeyboardModel()
    second_effect_read = len(FIRMWARE + HAND_BACK + ENTER) + 18
    return _run(model, folder=folder, should_stop=lambda: len(model.writes) >= second_effect_read)


@scenario("stop-flag-before-first-packet")
def _stop_at_once(folder):
    return _run(folder=folder, should_stop=lambda: True)


def _advance_at(index, seconds):
    def arrange(model):
        def on_write(packet):
            if len(model.writes) == index:
                model.clock.advance(seconds)
        model.on_write = on_write
    return arrange


SCENARIOS["deadline-at-effect-open"] = _with(_advance_at(len(FIRMWARE + HAND_BACK + ENTER) + 12 + 2, 11))
SCENARIOS["deadline-at-2c"] = _with(_advance_at(len(BEFORE_WRITE) - 1, 11))


# The exact packet lists.

def test_store_packet_list(tmp_path):
    run = SCENARIOS["store"](tmp_path)
    expected = _hex(
        "08 02 13 00",
        "08 05 01 00", "08 05 01 01", "08 05 01 02", "08 01 03 00 01 00 00",
        "08 02 03 00",
        "08 05 01 00", "08 05 01 01", "08 05 01 02", "08 01 03 00 02 00 00",
        "08 02 03 00",
        "08 02 03 00", "08 05 01 01", "08 0D 01 61 6D", "08 09 01", "08 08 01", "08 05 01 01",
        "08 02 03 00", "08 05 01 01", "08 0D 01 61 6D", "08 09 01", "08 08 01", "08 05 01 01",
        "08 02 03 00", "08 05 01 01", "08 0D 01 62 6D", "08 09 01", "08 08 01", "08 05 01 01",
        "08 02 03 00", "08 05 01 01", "08 0D 01 62 6D", "08 09 01", "08 08 01", "08 05 01 01",
        "08 05 01 01", "08 0D 01 62 6D", "08 09 01",
    ) + [_write_payload(trial.static_image((255, 255, 0)))] + _hex(
        "08 05 01 01",
        "08 02 03 00", "08 05 01 01", "08 0D 01 62 6D", "08 09 01", "08 08 01", "08 05 01 01",
        "08 02 03 00", "08 05 01 01", "08 0D 01 62 6D", "08 09 01", "08 08 01", "08 05 01 01",
        "08 05 01 00", "08 05 01 01", "08 05 01 02", "08 01 03 00 01 00 00", "08 02 03 00",
    )
    assert run.payloads == expected
    result = run.result
    assert result.verdict == STORED
    assert result.found == "FFFF00"
    assert result.written is True
    assert result.first_sent is True
    assert result.write_status == 0
    assert result.reason is None
    assert result.copy_path is None
    assert result.intent == INTENT_STATIC
    assert run.model.files[fx.FILE_EFFECT] == STATIC_YELLOW
    assert run.model.closed is True
    assert run.opened == [b"\\\\?\\hid#keyboard"]
    assert list(tmp_path.iterdir()) == []


def test_store_from_software_mode_sends_the_same_packets(tmp_path):
    assert SCENARIOS["store-from-software-mode"](tmp_path).payloads == SCENARIOS["store"](tmp_path).payloads


def test_factory_packet_list_and_note(tmp_path):
    run = SCENARIOS["factory"](tmp_path)
    assert run.payloads == BEFORE_WRITE + [_write_payload(trial.FACTORY_IMAGE)] + READ_BACK + LEAVE
    assert _write_packets(run.model)[0][8:8 + 136] == trial.FACTORY_IMAGE
    assert run.result.verdict == STORED
    assert run.result.found == "factory"
    assert run.model.files[fx.FILE_EFFECT] == trial.FACTORY_IMAGE


@pytest.mark.parametrize("name, found", [
    ("read-static", "004DFF"), ("read-factory", "factory"), ("read-other", "other"),
    ("read-unrecognised", "unrecognised"),
])
def test_read_only_packet_list(tmp_path, name, found):
    run = SCENARIOS[name](tmp_path)
    assert run.payloads == FIRMWARE + HAND_BACK + ENTER + READS + LEAVE
    result = run.result
    assert result.verdict == READ
    assert result.found == found
    assert result.written is False
    assert result.first_sent is True
    assert result.reason is None
    assert result.other_sha256 is None
    assert list(tmp_path.iterdir()) == []


@pytest.mark.parametrize("name, found", [("already-static", "FFFF00"), ("already-factory", "factory")])
def test_already_holds_writes_nothing(tmp_path, name, found):
    run = SCENARIOS[name](tmp_path)
    assert run.payloads == FIRMWARE + HAND_BACK + ENTER + READS + LEAVE
    assert run.result.verdict == ALREADY
    assert run.result.found == found
    assert run.result.written is False
    assert run.model.writes_taken == 0


# Outcomes after the write.

def _after_write(run) -> list:
    index = next(i for i, packet in enumerate(run.model.writes) if packet[2] == 0x06)
    return run.payloads[index + 1:]


def test_write_refused_by_keyboard(tmp_path):
    run = SCENARIOS["write-status-3"](tmp_path)
    assert run.result.verdict == REJECTED
    assert run.result.write_status == 3
    assert run.result.found == "factory"
    assert run.result.written is True
    assert _after_write(run) == READ_BACK + LEAVE


def test_write_not_taken(tmp_path):
    run = SCENARIOS["write-ignored"](tmp_path)
    assert run.result.verdict == NOT_TAKEN
    assert run.result.write_status == 0
    assert run.result.found == "factory"


def test_write_garbled_is_changed(tmp_path):
    run = SCENARIOS["write-garbled"](tmp_path)
    assert run.result.verdict == CHANGED
    assert run.result.found == "unrecognised"


def test_write_swapped_is_changed_with_the_colour_read(tmp_path):
    run = SCENARIOS["write-swapped"](tmp_path)
    assert run.result.verdict == CHANGED
    assert run.result.found == "00FFFF"
    assert run.result.found != "FFFF00"


def test_silent_write_waits_10_s_then_pings(tmp_path):
    run = SCENARIOS["write-reply-dropped"](tmp_path)
    assert run.sleeps == [QUIET_AFTER_SILENT_WRITE_S]
    assert _after_write(run) == PING + READ_BACK + LEAVE
    assert run.result.verdict == UNCONFIRMED
    assert run.result.write_status is None
    assert run.result.found == "FFFF00"
    assert run.result.written is True


def test_silent_write_pings_5_s_apart(tmp_path):
    run = SCENARIOS["write-reply-and-first-ping-dropped"](tmp_path)
    assert run.sleeps == [QUIET_AFTER_SILENT_WRITE_S, PING_EVERY_S]
    assert _after_write(run) == PING * 2 + READ_BACK + LEAVE
    assert run.result.verdict == UNCONFIRMED


def test_silent_write_and_silent_pings_skip_the_read_back(tmp_path):
    run = SCENARIOS["write-reply-and-all-pings-dropped"](tmp_path)
    assert PINGS_AFTER_SILENT_WRITE == 3
    assert run.sleeps == [QUIET_AFTER_SILENT_WRITE_S, PING_EVERY_S, PING_EVERY_S]
    assert _after_write(run) == PING * 3 + LEAVE          # no 08 05 01 01 between the last ping and the leave
    assert run.result.verdict == NOT_VERIFIED
    assert run.result.found == "unknown"
    assert run.result.written is True


@pytest.mark.parametrize("name, verdict, found", [
    ("write-hid-failed", NOT_TAKEN, "factory"),
    ("write-hid-failed-ignored", NOT_TAKEN, "factory"),
])
def test_failed_hid_write_counts_as_no_reply(tmp_path, name, verdict, found):
    run = SCENARIOS[name](tmp_path)
    assert run.result.written is True
    assert run.result.write_status is None
    assert run.sleeps == [QUIET_AFTER_SILENT_WRITE_S]
    assert run.result.verdict == verdict
    assert run.result.found == found


@pytest.mark.parametrize("name", ["read-back-status-9", "read-back-open-status-9", "read-back-reply-dropped",
                                  "read-back-copies-differ"])
def test_read_back_that_fails_is_not_verified(tmp_path, name):
    run = SCENARIOS[name](tmp_path)
    assert run.result.verdict == NOT_VERIFIED
    assert run.result.found == "unknown"
    assert run.result.written is True
    assert run.payloads[-len(LEAVE):] == LEAVE


@pytest.mark.parametrize("name", ["foreign-write-reply", "duplicate-write-reply", "foreign-in-read-back",
                                  "duplicate-in-read-back", "foreign-to-a-ping"])
def test_another_program_after_the_write_is_not_verified(tmp_path, name):
    run = SCENARIOS[name](tmp_path)
    assert run.result.verdict == NOT_VERIFIED
    assert run.result.found == "unknown"
    assert run.result.written is True
    assert run.payloads[-len(LEAVE):] == LEAVE


def test_foreign_write_reply_skips_the_read_back(tmp_path):
    run = SCENARIOS["foreign-write-reply"](tmp_path)
    assert _after_write(run) == LEAVE
    assert run.sleeps == []                               # no quiet and no pings either


def test_error_after_hand_over_counts_as_written(tmp_path):
    run = SCENARIOS["error-after-hand-over"](tmp_path)
    assert run.result.written is True
    assert run.result.verdict == NOT_VERIFIED
    assert run.result.found == "unknown"
    assert run.result.first_sent is True
    assert _after_write(run) == LEAVE
    assert run.model.closed is True


def test_stop_flag_is_not_looked_at_after_hand_over(tmp_path):
    run = SCENARIOS["stop-flag-after-hand-over"](tmp_path)
    assert run.result.verdict == STORED
    assert _after_write(run) == READ_BACK + LEAVE


def test_never_two_writes_in_the_model_either(tmp_path):
    run = SCENARIOS["store"](tmp_path)
    assert run.model.writes_taken == 1


# Effect from other software.

def test_other_effect_without_confirmation_asks(tmp_path):
    run = SCENARIOS["other-no-hash"](tmp_path)
    result = run.result
    assert result.verdict == NEEDS_CONFIRMATION
    assert result.other_sha256 == fx.sha256_hex(OTHER_CONTENT)
    assert result.found == "other"
    assert result.written is False
    assert _write_packets(run.model) == []
    assert list(tmp_path.iterdir()) == []
    assert run.payloads == FIRMWARE + HAND_BACK + ENTER + READS + LEAVE


def test_other_effect_with_matching_confirmation_saves_a_copy_first(tmp_path):
    run = SCENARIOS["other-matching-hash"](tmp_path)
    assert run.copy_before_write == [True]
    assert (tmp_path / COPY_FILE).read_bytes() == OTHER_CONTENT
    assert run.result.copy_path == str(tmp_path / COPY_FILE)
    assert run.result.verdict == STORED
    assert run.result.found == "FFFF00"
    assert run.payloads == BEFORE_WRITE + [_write_payload(STATIC_YELLOW)] + READ_BACK + LEAVE


def test_other_effect_with_matching_confirmation_restores_factory(tmp_path):
    run = SCENARIOS["other-matching-hash-factory"](tmp_path)
    assert run.result.verdict == STORED
    assert run.result.found == "factory"
    assert (tmp_path / COPY_FILE).read_bytes() == OTHER_CONTENT


def test_other_effect_with_mismatching_confirmation_asks_again(tmp_path):
    run = SCENARIOS["other-mismatching-hash"](tmp_path)
    result = run.result
    assert result.verdict == NEEDS_CONFIRMATION
    assert result.other_sha256 == fx.sha256_hex(OTHER_CONTENT)          # the current fingerprint
    assert result.reason == "the keyboard's effect changed since you confirmed"
    assert result.found == "other"
    assert result.written is False
    assert _write_packets(run.model) == []
    assert run.payloads == FIRMWARE + HAND_BACK + ENTER + READS + LEAVE
    assert list(tmp_path.iterdir()) == []


def test_other_effect_without_confirmation_has_no_reason(tmp_path):
    assert SCENARIOS["other-no-hash"](tmp_path).result.reason is None


def test_a_copy_folder_not_yet_there_is_made_and_the_store_writes(tmp_path):
    run = SCENARIOS["other-copy-folder-not-yet-there"](tmp_path)
    target = tmp_path / "new" / "LeanRGBControl" / COPY_FILE
    assert target.read_bytes() == OTHER_CONTENT
    assert run.result.copy_path == str(target)
    assert run.result.verdict == STORED
    assert run.payloads == BEFORE_WRITE + [_write_payload(STATIC_YELLOW)] + READ_BACK + LEAVE


@pytest.mark.parametrize("name", ["other-copy-folder-is-a-file", "other-copy-folder-under-a-file",
                                  "other-copy-exists"])
def test_copy_that_cannot_be_saved_refuses(tmp_path, name):
    run = SCENARIOS[name](tmp_path)
    _refused_with_nothing_written(run, "could not save a copy of the keyboard's effect")
    assert run.result.copy_path is None
    assert run.payloads == FIRMWARE + HAND_BACK + ENTER + READS + LEAVE


def test_existing_copy_is_left_alone(tmp_path):
    SCENARIOS["other-copy-exists"](tmp_path)
    assert (tmp_path / COPY_FILE).read_bytes() == b"earlier"


@scenario("other-copy-reads-back-different")
def _other_copy_differs(folder):
    real_write_bytes = Path.write_bytes

    def write_bytes(path, data):
        return real_write_bytes(path, data[:-1] + bytes([data[-1] ^ 1]))

    Path.write_bytes = write_bytes
    try:
        return _run(_model(effect=OTHER_CONTENT), folder=folder, replace_sha256=fx.sha256_hex(OTHER_CONTENT))
    finally:
        Path.write_bytes = real_write_bytes


def test_copy_that_reads_back_different_refuses(tmp_path):
    run = SCENARIOS["other-copy-reads-back-different"](tmp_path)
    _refused_with_nothing_written(run, "could not save a copy of the keyboard's effect")
    assert run.result.copy_path is None


def test_copy_name():
    assert COPY_NAME.format(WHEN) == COPY_FILE


# Refusals before the write.

@pytest.mark.parametrize("name, reason, found", [
    ("firmware-5.13.82", "firmware 5.13.81 needed, this keyboard has 5.13.82", None),
    ("layers-different", "its profile is set up differently", None),
    ("effect-unrecognised", "it holds an effect of a kind this app cannot replace", "unrecognised"),
    ("effect-unrecognised-factory", "it holds an effect of a kind this app cannot replace", "unrecognised"),
    ("effect-missing", "the keyboard refused to be read (status 1)", None),
    ("open-status-3-twice", "the keyboard refused to be read (status 3)", None),
    ("effect-length-137", "its stored effect has an unexpected size", None),
    ("length-reply-2c-137", "its stored effect has an unexpected size", "factory"),
    ("layers-read-status-5", "the keyboard refused to be read (status 5)", None),
    ("layers-length-status-5", "the keyboard refused to be read (status 5)", None),
    ("effect-copies-differ", "the keyboard gave two different answers", None),
    ("layers-incomplete", "the keyboard's answer was incomplete", None),
    ("mode-not-software", "the keyboard did not switch to app control", None),
    ("stop-flag-at-second-effect-read", "the app is closing", None),
    ("deadline-at-effect-open", "the keyboard took too long; nothing was written", None),
    ("deadline-at-2c", "the keyboard took too long; nothing was written", "factory"),
])
def test_refusals_write_nothing_and_leave(tmp_path, name, reason, found):
    run = SCENARIOS[name](tmp_path)
    _refused_with_nothing_written(run, reason)
    assert run.result.found == found


def test_firmware_refusal_sends_only_the_firmware_read_and_the_leave(tmp_path):
    run = SCENARIOS["firmware-5.13.82"](tmp_path)
    assert run.payloads == FIRMWARE + LEAVE


def test_open_status_3_once_is_retried(tmp_path):
    run = SCENARIOS["open-status-3-once"](tmp_path)
    assert run.result.verdict == STORED


def test_stop_flag_before_the_first_packet_sends_nothing(tmp_path):
    run = SCENARIOS["stop-flag-before-first-packet"](tmp_path)
    assert run.result.verdict == REFUSED
    assert run.result.reason == "the app is closing"
    assert run.result.first_sent is False
    assert run.model.writes == []
    assert run.model.closed is True


@pytest.mark.parametrize("index", range(len(BEFORE_WRITE)))
def test_dropped_reply_before_the_write_refuses(tmp_path, index):
    run = SCENARIOS[f"drop-{index:02d}"](tmp_path)
    _refused_with_nothing_written(run, NO_ANSWER)
    assert run.payloads[:index + 1] == BEFORE_WRITE[:index + 1]
    assert run.payloads[index + 1:] == LEAVE
    assert run.result.found == ("factory" if index >= FIRST_AFTER_EFFECT_READS else None)


@pytest.mark.parametrize("kind", ["foreign", "duplicate", "queued"])
@pytest.mark.parametrize("index", range(len(BEFORE_WRITE)))
def test_another_program_before_the_write_refuses(tmp_path, kind, index):
    run = SCENARIOS[f"{kind}-{index:02d}"](tmp_path)
    _refused_with_nothing_written(run, ANOTHER_PROGRAM)
    caught_at = index + 1 if kind == "duplicate" else index        # a duplicate shows at the next request
    known = caught_at >= FIRST_AFTER_EFFECT_READS
    assert run.result.found == ("factory" if known else None)


def test_lengths_not_1025_send_nothing(tmp_path):
    for lengths in ((65, 1025), (1025, 65), (0, 0), (1025, 1024), (1024, 1025), (65, 65)):
        model = KeyboardModel()
        run = _run(model, folder=tmp_path, lengths=lengths)
        assert run.result.verdict == REFUSED
        assert run.result.reason == "this keyboard's USB connection is not the one this app knows"
        assert run.result.first_sent is False
        assert run.result.written is False
        assert model.writes == []
        assert model.closed is True


def test_opener_that_raises_sends_nothing(tmp_path):
    def opener(path):
        raise OSError("cannot open")

    run = _run(folder=tmp_path, opener=opener)
    assert run.result.verdict == REFUSED
    assert run.result.reason == NO_ANSWER
    assert run.result.first_sent is False
    assert run.model.writes == []


def test_bad_colour_is_an_internal_error_with_nothing_sent(tmp_path):
    run = _run(folder=tmp_path, rgb=(256, 0, 0))
    assert run.result.verdict == REFUSED
    assert run.result.reason == "internal error"
    assert run.model.writes == []
    assert run.model.closed is True


def test_unexpected_error_before_the_write_is_an_internal_error(tmp_path):
    model = KeyboardModel()
    real_read = model.read

    def read(size, timeout_ms):
        if len(model.writes) == 3 and timeout_ms > 1:
            raise ValueError("broken")
        return real_read(size, timeout_ms)

    model.read = read
    run = _run(model, folder=tmp_path)
    _refused_with_nothing_written(run, "internal error")


# Time notes.

@pytest.mark.parametrize("name", ["write-reply-and-all-pings-dropped", "write-reply-dropped", "store",
                                  "drop-00", "drop-37"])
def test_no_note_gap_over_10_s(tmp_path, name):
    run = SCENARIOS[name](tmp_path)
    assert len(run.notes) >= 2 * len(run.model.writes)
    gaps = [later - earlier for earlier, later in zip(run.notes, run.notes[1:])]
    assert max(gaps) <= 10


def test_notes_around_the_quiet_and_the_ping_gaps(tmp_path):
    run = SCENARIOS["write-reply-and-all-pings-dropped"](tmp_path)
    for seconds in run.sleeps:
        assert any(later - earlier == seconds for earlier, later in zip(run.notes, run.notes[1:]))


# classify_outcome.

SENT, BEFORE, OTHER_AFTER = STATIC_YELLOW, trial.FACTORY_IMAGE, STATIC_BLUE


@pytest.mark.parametrize("status, after, disturbed, verdict", [
    (0, SENT, False, STORED),
    (3, SENT, False, UNCONFIRMED),
    (None, SENT, False, UNCONFIRMED),
    (3, BEFORE, False, REJECTED),
    (0, BEFORE, False, NOT_TAKEN),
    (None, BEFORE, False, NOT_TAKEN),
    (0, OTHER_AFTER, False, CHANGED),
    (None, OTHER_AFTER, False, CHANGED),
    (0, None, False, NOT_VERIFIED),
    (0, SENT, True, NOT_VERIFIED),
    (None, None, True, NOT_VERIFIED),
])
def test_classify_outcome(status, after, disturbed, verdict):
    assert classify_outcome(SENT, BEFORE, status, after, disturbed) == verdict


def test_verdict_texts():
    assert (REFUSED, NEEDS_CONFIRMATION, ALREADY, READ) == ("refused", "needs confirmation", "already holds", "read")
    assert (STORED, UNCONFIRMED, REJECTED) == ("stored", "stored, not confirmed", "refused by keyboard")
    assert (NOT_TAKEN, CHANGED, NOT_VERIFIED) == ("not taken", "changed", "not verified")
    assert (QUIET_AFTER_SILENT_WRITE_S, PINGS_AFTER_SILENT_WRITE, PING_EVERY_S) == (10, 3, 5)


def test_store_result_defaults():
    result = StoreResult(intent=INTENT_READ, verdict=READ)
    assert (result.written, result.write_status, result.found, result.reason, result.other_sha256,
            result.copy_path, result.first_sent) == (False, None, None, None, None, None, False)


# The opener.

def test_open_effect_device_looks_up_hidutil_at_call_time(monkeypatch):
    device = object()
    monkeypatch.setattr(hidutil, "report_lengths", lambda path: (1025, 1025))
    monkeypatch.setattr(hidutil, "open_path", lambda path: device)
    assert open_effect_device(b"path") == (device, 1025, 1025)


def test_run_effect_default_opener_is_open_effect_device():
    import inspect
    assert inspect.signature(run_effect).parameters["opener"].default is ks.open_effect_device


# Input from another program after the write: never "stored".

def _read_back_occurrence(index: int) -> tuple[int, int]:
    """(command, number of earlier requests with that command) for read-back request `index`."""
    command = READ_BACK[index][1]
    earlier = BEFORE_WRITE + READ_BACK[:index]
    return command, sum(1 for packet in earlier if packet[1] == command)


for _index in range(len(READ_BACK)):
    _command, _after = _read_back_occurrence(_index)
    SCENARIOS[f"read-back-foreign-{_index:02d}"] = _with(
        lambda m, c=_command, a=_after: m.foreign_reply_before(c, after=a))
    SCENARIOS[f"read-back-duplicate-{_index:02d}"] = _with(
        lambda m, c=_command, a=_after: m.duplicate_reply_before(c, after=a))


def _at_ping(ping, kind):
    def arrange(model):
        model.drop_reply(0x06)
        for _ in range(ping):
            model.drop_reply(0x12)
        getattr(model, f"{kind}_reply_before")(0x12, after=ping)
    return arrange


for _ping in range(PINGS_AFTER_SILENT_WRITE):
    for _kind in ("foreign", "duplicate"):
        SCENARIOS[f"ping-{_ping}-{_kind}"] = _with(_at_ping(_ping, _kind))


def _input_after_the_last_reply(model):
    """Unasked input arrives just after the reply to the read-back's final close was read."""
    last_close = len(BEFORE_WRITE) + 1 + len(READ_BACK)
    real_read = model.read
    state = {"done": False}

    def read(size, timeout_ms):
        got = real_read(size, timeout_ms)
        if got and not state["done"] and len(model.writes) == last_close:
            state["done"] = True
            model.queue_input(bytes.fromhex("00FF00"))
        return got

    model.read = read


SCENARIOS["input-after-the-last-read-back-reply"] = _with(_input_after_the_last_reply)


@pytest.mark.parametrize("name", [f"read-back-{kind}-{index:02d}" for kind in ("foreign", "duplicate")
                                  for index in range(len(READ_BACK))]
                         + [f"ping-{ping}-{kind}" for ping in range(PINGS_AFTER_SILENT_WRITE)
                            for kind in ("foreign", "duplicate")]
                         + ["input-after-the-last-read-back-reply"])
def test_another_program_in_the_pings_or_read_back_is_never_stored(tmp_path, name):
    run = SCENARIOS[name](tmp_path)
    assert run.result.verdict == NOT_VERIFIED
    assert run.result.found == "unknown"
    assert run.result.written is True
    assert run.payloads[-len(LEAVE):] == LEAVE


def test_read_back_ends_with_16_reads_of_1_ms(tmp_path):
    model = KeyboardModel()
    marks = []
    model.on_write = lambda packet: marks.append(len(model.reads))
    run = _run(model, folder=tmp_path)
    assert run.result.verdict == STORED
    first_leave = len(BEFORE_WRITE) + 1 + len(READ_BACK)
    reads = model.reads[marks[first_leave - 1]:marks[first_leave]]
    # the reply to the last close, then the 16 reads of the listen, then the leave's first discard read
    assert reads[1:17] == [(1024, 1)] * 16
    assert len(reads) == 18


# KeyboardInterrupt and SystemExit.

def _raise_at(model, exception, *, after_write: bool, packet_index: int = 0):
    """Raise `exception` once at the `packet_index`-th packet (counted after the 06 when `after_write`)."""
    real_write = model.write
    state = {"count": 0, "done": False}

    def write(packet):
        if not state["done"] and (model.writes_taken > 0 or not after_write) and bytes(packet)[2] != 0x06:
            if state["count"] == packet_index:
                state["done"] = True
                model.writes.append(bytes(packet))
                raise exception()
            state["count"] += 1
        return real_write(packet)

    model.write = write


@pytest.mark.parametrize("exception", [KeyboardInterrupt, SystemExit])
@pytest.mark.parametrize("packet_index", [0, 4, 12])
def test_interrupt_after_the_write_returns_a_written_result(tmp_path, exception, packet_index):
    model = KeyboardModel()
    _raise_at(model, exception, after_write=True, packet_index=packet_index)
    run = _run(model, folder=tmp_path)
    assert run.result.written is True
    assert run.result.verdict == NOT_VERIFIED
    assert run.result.found == "unknown"
    assert run.payloads[-len(LEAVE):] == LEAVE
    assert model.closed is True


@pytest.mark.parametrize("exception", [KeyboardInterrupt, SystemExit])
def test_interrupt_in_the_quiet_after_a_silent_write_returns_a_written_result(tmp_path, exception):
    model = KeyboardModel()
    model.drop_reply(0x06)

    def sleep(seconds):
        raise exception()

    errors = _guard(model)
    result = run_effect(b"p", intent=INTENT_STATIC, rgb=YELLOW, copy_folder=tmp_path,
                        opener=lambda path: (model, 1025, 1025), clock=model.clock, sleep=sleep)
    assert errors == []
    assert (result.written, result.verdict, result.found) == (True, NOT_VERIFIED, "unknown")
    assert _payloads(model)[-len(LEAVE):] == LEAVE


@pytest.mark.parametrize("exception", [KeyboardInterrupt, SystemExit])
def test_interrupt_before_the_write_still_propagates_after_the_leave(tmp_path, exception):
    model = KeyboardModel()
    _raise_at(model, exception, after_write=False, packet_index=5)
    with pytest.raises(exception):
        run_effect(b"p", intent=INTENT_STATIC, rgb=YELLOW, copy_folder=tmp_path,
                   opener=lambda path: (model, 1025, 1025), clock=model.clock, sleep=lambda s: None)
    assert model.writes_taken == 0
    assert _payloads(model)[-len(LEAVE):] == LEAVE
    assert model.closed is True


# The read-back's time limit.

@scenario("read-back-too-slow")
def _read_back_too_slow(folder):
    model = KeyboardModel()

    def on_write(packet):
        if model.writes_taken > 0:
            model.clock.advance(3)

    model.on_write = on_write
    return _run(model, folder=folder)


def test_read_back_stops_after_10_s(tmp_path):
    run = SCENARIOS["read-back-too-slow"](tmp_path)
    assert READ_BACK_LIMIT_S == 10
    assert _after_write(run) == READ_BACK[:4] + LEAVE      # a 5th request would start 12 s in
    assert run.result.verdict == NOT_VERIFIED
    assert run.result.found == "unknown"


@scenario("read-back-reply-wait-capped")
def _read_back_wait_capped(folder):
    model = KeyboardModel()
    state = {"advanced": False}

    def on_write(packet):
        if model.writes_taken > 0 and not state["advanced"]:
            state["advanced"] = True
            model.clock.advance(9.5)

    model.on_write = on_write
    model.drop_reply(0x02, after=7)                    # the read-back's first mode read
    return _run(model, folder=folder)


def test_read_back_reply_wait_ends_with_the_limit(tmp_path):
    run = SCENARIOS["read-back-reply-wait-capped"](tmp_path)
    assert run.result.verdict == NOT_VERIFIED
    waits = [timeout for _, timeout in run.model.reads if timeout > 1]
    assert 400 <= min(waits) <= 500                    # 10 s - 9.5 s, less the discard reads
    assert _after_write(run) == READ_BACK[:2] + LEAVE


def test_read_back_limit_does_not_touch_a_normal_store(tmp_path):
    assert SCENARIOS["store"](tmp_path).result.verdict == STORED


# Last in the file, so that every scenario above is registered.

@pytest.mark.parametrize("name", sorted(SCENARIOS))
def test_never_two_writes(tmp_path, name):
    run = SCENARIOS[name](tmp_path)
    assert len(_write_packets(run.model)) <= 1
    assert run.model.writes_taken <= 1
    assert run.result.written == (len(_write_packets(run.model)) == 1)
    assert not any(packet[2] == 0x07 for packet in run.model.writes)
    if run.result.first_sent:
        assert run.payloads[-len(LEAVE):] == LEAVE
    assert run.model.closed is True
