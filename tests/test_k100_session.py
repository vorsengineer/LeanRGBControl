"""The K100 RGB AIR store session: its packet table, its strict requests and the single write routine."""
import pytest

from leanrgbcontrol import k100_effect as fx
from leanrgbcontrol.k100_store import (
    DISCARD_TIMEOUT_MS,
    HAND_OVER_DEADLINE_S,
    INTENT_FACTORY,
    INTENT_READ,
    INTENT_STATIC,
    REPORT_LEN,
    WRITE_PREFIX,
    EffectSession,
    Refused,
    Stop,
)
from leanrgbcontrol.storetrial import images as trial
from tests.k100_fake import MODE_HARDWARE, MODE_SOFTWARE, KeyboardModel

YELLOW = (255, 255, 0)
GET_MODE = bytes.fromhex("08020300")
GET_FIRMWARE = bytes.fromhex("08021300")
PING = bytes.fromhex("0812")
CLOSE_0 = bytes.fromhex("08050100")
CLOSE_1 = bytes.fromhex("08050101")
CLOSE_2 = bytes.fromhex("08050102")
SET_SOFTWARE = bytes.fromhex("08010300020000")
SET_HARDWARE = bytes.fromhex("08010300010000")
OPEN_LAYERS = bytes.fromhex("080D01616D")
OPEN_EFFECT = bytes.fromhex("080D01626D")
LENGTH = bytes.fromhex("080901")
READ = bytes.fromhex("080801")
TABLE = [GET_MODE, GET_FIRMWARE, PING, CLOSE_0, CLOSE_1, CLOSE_2, SET_SOFTWARE, SET_HARDWARE,
         OPEN_LAYERS, OPEN_EFFECT, LENGTH, READ]
LEAVE = [CLOSE_0, CLOSE_1, CLOSE_2, SET_HARDWARE, GET_MODE]
OTHER_CONTENT = bytes([0x22, 0x00, 0x05]) + trial.FACTORY_IMAGE[3:]        # factory with byte 2 = 05
UNRECOGNISED_CONTENT = trial.FACTORY_IMAGE[:50] + bytes([trial.FACTORY_IMAGE[50] ^ 0x01]) + trial.FACTORY_IMAGE[51:]


def _session(model=None, *, intent=INTENT_STATIC, rgb=None, **options):
    model = model if model is not None else KeyboardModel()
    if intent == INTENT_STATIC and rgb is None:
        rgb = YELLOW
    session = EffectSession(model, in_len=REPORT_LEN, out_len=REPORT_LEN, intent=intent, rgb=rgb,
                            clock=model.clock, **options)
    return model, session


def _packet(payload: bytes) -> bytes:
    return b"\x00" + payload + bytes(REPORT_LEN - 1 - len(payload))


def _payloads(model, start=0) -> list:
    """The packets written from `start` on, report id and trailing zeros removed (small packets only)."""
    return [packet[1:].rstrip(b"\x00") for packet in model.writes[start:]]


def _forms(payloads) -> list:
    """`payloads` as `_payloads` gives them: trailing zeros removed."""
    return [payload.rstrip(b"\x00") for payload in payloads]


def _write_packets(model) -> list:
    return [packet for packet in model.writes if packet[2] == 0x06]


STEPS = ("firmware", "hand_back", "enter", "layers1", "layers2", "effect1", "effect2", "open")


def _prepare(session, model, *, skip=(), at=None, stops=()):
    """Run phase 1 and 2a to 2c step by step; returns the content of the first 6D62 copy (or None).

    `at[name](model, session)` runs just before step `name`; steps in `stops` must raise Stop.
    """
    at = at or {}
    actions = {
        "firmware": session.firmware,
        "hand_back": session.hand_back,
        "enter": session.enter,
        "layers1": lambda: session.read_file(fx.FILE_LAYERS),
        "layers2": lambda: session.read_file(fx.FILE_LAYERS),
        "effect1": lambda: session.read_file(fx.FILE_EFFECT),
        "effect2": lambda: session.read_file(fx.FILE_EFFECT),
        "open": session.open_for_write,
    }
    content = None
    for name in STEPS:
        if name in at:
            at[name](model, session)
        if name in skip:
            continue
        if name in stops:
            with pytest.raises(Stop):
                actions[name]()
            continue
        result = actions[name]()
        if name == "effect1":
            content = result.data
    if "write" in at:
        at["write"](model, session)
    return content


# The constructor.

@pytest.mark.parametrize("options", [
    pytest.param(dict(in_len=65, out_len=65, intent=INTENT_READ), id="lengths-65-65"),
    pytest.param(dict(in_len=1025, out_len=65, intent=INTENT_READ), id="lengths-1025-65"),
    pytest.param(dict(in_len=65, out_len=1025, intent=INTENT_READ), id="lengths-65-1025"),
    pytest.param(dict(in_len=1025, out_len=1025, intent="write"), id="intent-write"),
    pytest.param(dict(in_len=1025, out_len=1025, intent=INTENT_STATIC), id="static-without-rgb"),
    pytest.param(dict(in_len=1025, out_len=1025, intent=INTENT_STATIC, rgb=(256, 0, 0)), id="static-rgb-256"),
    pytest.param(dict(in_len=1025, out_len=1025, intent=INTENT_STATIC, rgb=(0, 0)), id="static-rgb-two"),
    pytest.param(dict(in_len=1025, out_len=1025, intent=INTENT_STATIC, rgb=(1.0, 0, 0)), id="static-rgb-float"),
    pytest.param(dict(in_len=1025, out_len=1025, intent=INTENT_READ, rgb=YELLOW), id="rgb-with-read"),
    pytest.param(dict(in_len=1025, out_len=1025, intent=INTENT_FACTORY, rgb=YELLOW), id="rgb-with-factory"),
])
def test_constructor_refuses(options):
    model = KeyboardModel()
    with pytest.raises(ValueError):
        EffectSession(model, **options)
    assert model.writes == []


def test_constructor_takes_the_three_intents():
    for intent, rgb in ((INTENT_READ, None), (INTENT_STATIC, YELLOW), (INTENT_FACTORY, None)):
        _, session = _session(intent=intent, rgb=rgb)
        assert (session.write_handed, session.disturbed, session.first_sent) == (False, False, False)


# The plain send: the packet table.

@pytest.mark.parametrize("payload", [pytest.param(p, id=p.hex()) for p in TABLE])
def test_plain_send_table(payload):
    model, session = _session()
    session._send(payload)
    session._send(payload + bytes(REPORT_LEN - 1 - len(payload)))
    session._send(list(payload) + [0x00] * 3)
    session._send(bytearray(payload))
    assert model.writes == [_packet(payload)] * 4
    assert session.write_handed is False


def _passing(make_payload):
    passed = set()
    for value in range(256):
        model, session = _session()
        try:
            session._send(make_payload(value))
        except Refused:
            assert model.writes == []
            continue
        assert len(model.writes) == 1
        passed.add(value)
    return passed


IMAGE = trial.static_image(YELLOW)


@pytest.mark.parametrize("make_payload, expected", [
    (lambda cmd: [0x08, cmd], {0x12}),
    (lambda cmd: [0x08, cmd, 0x00], {0x12}),
    (lambda cmd: [0x08, cmd, 0x01], {0x05, 0x08, 0x09}),     # 08 05 01: close handle 0 without its 00
    (lambda cmd: [0x08, cmd, 0x01, 0x00], {0x05, 0x08, 0x09}),
    (lambda cmd: [0x08, cmd, 0x01, 0x01], {0x05}),
    (lambda cmd: [0x08, cmd, 0x01, 0x02], {0x05}),
    (lambda cmd: [0x08, cmd, 0x01, 0x03], set()),
    (lambda cmd: [0x08, cmd, 0x00], {0x12}),
    (lambda cmd: [0x08, cmd, 0x02], set()),
    (lambda cmd: [0x08, cmd, 0x03, 0x00], {0x02}),
    (lambda cmd: [0x08, cmd, 0x13, 0x00], {0x02}),
    (lambda cmd: [0x08, cmd, 0x36, 0x00], set()),
    (lambda cmd: [0x08, cmd, 0x12, 0x00], set()),
    (lambda cmd: [0x08, cmd, 0x00, 0x22], set()),
    (lambda cmd: [0x08, cmd, 0x00, 0x01], set()),
    (lambda cmd: [0x08, cmd, 0x01, 0x61, 0x6D], {0x0D}),
    (lambda cmd: [0x08, cmd, 0x01, 0x62, 0x6D], {0x0D}),
    (lambda cmd: [0x08, cmd, 0x01, 0x60, 0x6D], set()),
    (lambda cmd: [0x08, cmd, 0x00, 0x62, 0x6D], set()),
    (lambda cmd: [0x08, cmd, 0x02, 0x62, 0x6D], set()),
    (lambda cmd: [0x08, cmd, 0x03, 0x00, 0x02, 0x00, 0x00], {0x01}),
    (lambda cmd: [0x08, cmd, 0x03, 0x00, 0x01, 0x00, 0x00], {0x01}),
    (lambda cmd: [0x08, cmd, 0x03, 0x00, 0x03, 0x00, 0x00], set()),
    (lambda cmd: [0x08, cmd, 0x02, 0x00, 0xE7, 0x03, 0x00], set()),
    (lambda cmd: [0x08, cmd, 0x01, 0x88, 0x00, 0x00, 0x00] + list(IMAGE), set()),
    (lambda cmd: [0x08, cmd, 0x00, 0x9D, 0x01, 0x00, 0x00, 0x12, 0x00], set()),
])
def test_nothing_else_passes_for_any_command_byte(make_payload, expected):
    assert _passing(make_payload) == expected


@pytest.mark.parametrize("tail", [bytes([0x12]), bytes.fromhex("020300"), bytes.fromhex("050101")])
def test_first_byte_other_than_08_refused(tail):
    assert _passing(lambda first: [first] + list(tail)) == {0x08}


@pytest.mark.parametrize("payload", [
    pytest.param(WRITE_PREFIX + IMAGE, id="write-static"),
    pytest.param(WRITE_PREFIX + trial.FACTORY_IMAGE, id="write-factory"),
    pytest.param(WRITE_PREFIX, id="write-prefix-only"),
    pytest.param(bytes.fromhex("0806"), id="06-alone"),
    pytest.param(bytes.fromhex("080600"), id="06-handle-0"),
    pytest.param(bytes.fromhex("0807019D"), id="07"),
])
def test_write_command_never_passes_the_plain_send(payload):
    model, session = _session()
    _prepare(session, model)
    sent = len(model.writes)
    with pytest.raises(Refused):
        session._send(payload)
    with pytest.raises(Refused):
        session.request(payload)
    assert len(model.writes) == sent
    assert model.writes_taken == 0
    assert session.write_handed is False


@pytest.mark.parametrize("payload", [
    pytest.param(GET_MODE + b"\x01", id="get-mode-trailing-01"),
    pytest.param(CLOSE_1 + b"\x00\x00\x07", id="close-trailing-07"),
    pytest.param(LENGTH + b"\x00" * 1000 + b"\x01", id="length-far-trailing-01"),
    pytest.param(OPEN_EFFECT + b"\xFF", id="open-trailing-FF"),
    pytest.param(b"", id="empty"),
    pytest.param(bytes(10), id="zeros"),
    pytest.param(PING + bytes(REPORT_LEN - 1 - len(PING) + 1), id="longer-than-a-report"),
    pytest.param([0x08, 0x12, 256], id="value-256"),
    pytest.param([0x08, 0x12, -1], id="value-negative"),
    pytest.param([0x08, 18.0], id="float"),
    pytest.param("0812", id="text"),
    pytest.param(None, id="none"),
])
def test_other_packets_refused(payload):
    model, session = _session()
    with pytest.raises(Refused):
        session._send(payload)
    assert model.writes == []
    assert session.first_sent is False


def test_send_reports_a_failed_hid_write():
    model, session = _session()
    model.fail_write(0x12)
    with pytest.raises(Stop, match="the keyboard did not answer"):
        session._send(PING)
    assert session.first_sent is True


# The happy path.

def _write_ok(intent=INTENT_STATIC, rgb=None, model=None, **options):
    model, session = _session(model, intent=intent, rgb=rgb, **options)
    content = _prepare(session, model)
    image = fx.image_for(content, (rgb or YELLOW) if intent == INTENT_STATIC else None)
    return model, session, image, session.write(image)


def test_happy_path_conditions():
    model, session = _session()
    content = _prepare(session, model)
    assert content == trial.FACTORY_IMAGE
    image = fx.image_for(content, (255, 255, 0))
    assert session.write(image) == 0
    assert model.writes_taken == 1
    assert _write_packets(model) == [b"\x00" + WRITE_PREFIX + image + bytes(REPORT_LEN - 1 - 7 - 136)]
    assert model.writes[-1] == _write_packets(model)[0]
    assert model.files[fx.FILE_EFFECT] == trial.static_image((255, 255, 0))
    assert session.write_handed is True
    assert session.disturbed is False
    assert session.first_sent is True


def test_happy_path_packets_up_to_the_write():
    model, session = _session()
    _prepare(session, model)
    one_read = lambda open_form: [GET_MODE, CLOSE_1, open_form, LENGTH, READ, CLOSE_1]
    assert _payloads(model) == [p.rstrip(b"\x00") for p in (
        [GET_FIRMWARE, CLOSE_0, CLOSE_1, CLOSE_2, SET_HARDWARE, GET_MODE, CLOSE_0, CLOSE_1, CLOSE_2,
         SET_SOFTWARE, GET_MODE]
        + one_read(OPEN_LAYERS) * 2 + one_read(OPEN_EFFECT) * 2 + [CLOSE_1, OPEN_EFFECT, LENGTH])]


def test_factory_intent_writes_the_factory_image():
    model = KeyboardModel()
    model.set_file(fx.FILE_EFFECT, trial.static_image((0, 0x4D, 0xFF)))
    model, session, image, status = _write_ok(INTENT_FACTORY, model=model)
    assert image == trial.FACTORY_IMAGE
    assert status == 0
    assert model.files[fx.FILE_EFFECT] == trial.FACTORY_IMAGE


def test_other_effect_with_its_hash_is_written():
    model = KeyboardModel()
    model.set_file(fx.FILE_EFFECT, OTHER_CONTENT)
    model, session, image, status = _write_ok(model=model, replace_sha256=fx.sha256_hex(OTHER_CONTENT))
    assert image == trial.static_image(YELLOW)
    assert status == 0
    assert model.writes_taken == 1


def test_open_status_3_gets_one_close_and_one_more_open():
    model, session = _session()
    _prepare(session, model, skip={"open"})
    start = len(model.writes)
    model.answer_status(0x0D, 3)
    session.open_for_write()
    assert _payloads(model, start) == _forms([CLOSE_1, OPEN_EFFECT, CLOSE_1, OPEN_EFFECT, LENGTH])
    assert session.write(fx.image_for(trial.FACTORY_IMAGE, YELLOW)) == 0


# The write's conditions.

def _mode_read_0001(model, session):
    model.mode = MODE_HARDWARE
    session.request(GET_MODE)
    model.mode = MODE_SOFTWARE


def _keyboard_in_software_mode(model, session):
    model.mode = MODE_SOFTWARE


def _length_89(model, session):
    model.answer_data(0x09, bytes.fromhex("080D89000000"))


def _manual_open(model, session):
    session.request(CLOSE_1)
    session.request(OPEN_EFFECT)
    session.request(LENGTH)


STATIC_IMAGE = trial.static_image(YELLOW)
CASES = {
    "intent-read": dict(intent=INTENT_READ),
    "no-firmware": dict(skip={"firmware"}),
    "firmware-5.13.82": dict(before=lambda m: setattr(m, "firmware", bytes.fromhex("050D5200")),
                             stops={"firmware"}),
    "firmware-status-5": dict(before=lambda m: setattr(m, "firmware_status", 5), stops={"firmware"}),
    "no-enter": dict(skip={"enter"}, at={"layers1": _keyboard_in_software_mode}),
    "mode-read-0001-after-enter": dict(at={"open": _mode_read_0001}),
    "mode-read-0001-before-the-reads": dict(at={"layers1": _mode_read_0001}),
    "mode-read-unanswered-after-enter": dict(
        at={"open": lambda m, s: (m.drop_reply(0x02), s.request(GET_MODE))}),
    "hand-back-after-enter": dict(at={"open": lambda m, s: (s.hand_back(), setattr(m, "mode", MODE_SOFTWARE))}),
    "one-copy-of-6D61": dict(skip={"layers2"}),
    "no-copy-of-6D61": dict(skip={"layers1", "layers2"}),
    "6D61-different": dict(before=lambda m: m.set_file(fx.FILE_LAYERS, bytes.fromhex("696C01000800636D"))),
    "6D61-copies-differ": dict(
        at={"layers2": lambda m, s: m.set_file(fx.FILE_LAYERS, bytes.fromhex("696C01000800636D"))}),
    "6D61-read-before-enter": dict(skip={"layers1", "layers2"},
                                   at={"enter": lambda m, s: (setattr(m, "mode", MODE_SOFTWARE),
                                                              s.read_file(fx.FILE_LAYERS),
                                                              s.read_file(fx.FILE_LAYERS))}),
    "one-copy-of-6D62": dict(skip={"effect2"}),
    "copies-of-6D62-differ": dict(
        at={"effect2": lambda m, s: m.set_file(fx.FILE_EFFECT, trial.static_image((1, 2, 3)))}),
    "6D62-unrecognised": dict(before=lambda m: m.set_file(fx.FILE_EFFECT, UNRECOGNISED_CONTENT),
                              image=STATIC_IMAGE),
    "6D62-137-bytes": dict(before=lambda m: m.set_file(fx.FILE_EFFECT, trial.FACTORY_IMAGE + b"\x00"),
                           image=STATIC_IMAGE, stops={"open"}),
    "6D62-incomplete": dict(at={"effect2": lambda m, s: m.answer_status(0x08, 9)}),
    "other-without-hash": dict(before=lambda m: m.set_file(fx.FILE_EFFECT, OTHER_CONTENT)),
    "other-with-hash-of-other-bytes": dict(before=lambda m: m.set_file(fx.FILE_EFFECT, OTHER_CONTENT),
                                           options=dict(replace_sha256=fx.sha256_hex(trial.FACTORY_IMAGE))),
    "other-with-upper-case-hash": dict(before=lambda m: m.set_file(fx.FILE_EFFECT, OTHER_CONTENT),
                                       options=dict(replace_sha256=fx.sha256_hex(OTHER_CONTENT).upper())),
    "no-open-for-write": dict(skip={"open"}),
    "open-by-hand": dict(skip={"open"}, at={"write": _manual_open}),
    "open-again-by-hand-after-open": dict(at={"write": _manual_open}),
    "length-reply-080D89": dict(at={"open": _length_89}, stops={"open"}),
    "ping-after-open": dict(at={"write": lambda m, s: s.ping()}),
    "close-0-after-open": dict(at={"write": lambda m, s: s.request(CLOSE_0)}),
    "mode-read-after-open": dict(at={"write": lambda m, s: s.request(GET_MODE)}),
    "read-6D62-after-open": dict(at={"write": lambda m, s: s.read_file(fx.FILE_EFFECT)}),
    "image-for-another-colour": dict(image=trial.static_image((255, 0, 0))),
    "factory-image-for-static-intent": dict(image=trial.FACTORY_IMAGE),
    "static-image-for-factory-intent": dict(intent=INTENT_FACTORY, image=STATIC_IMAGE),
    "image-135-bytes": dict(image=STATIC_IMAGE[:135]),
    "image-137-bytes": dict(image=STATIC_IMAGE + b"\x00"),
    "image-as-list": dict(image=list(STATIC_IMAGE)),
}
# The condition that refuses each case: every other condition holds, so each is pinned alone.
REFUSED_BY = {
    "intent-read": 1,
    "no-firmware": 2, "firmware-5.13.82": 2, "firmware-status-5": 2,
    "no-enter": 3, "mode-read-0001-after-enter": 3, "mode-read-0001-before-the-reads": 3,
    "mode-read-unanswered-after-enter": 3, "hand-back-after-enter": 3,
    "one-copy-of-6D61": 4, "no-copy-of-6D61": 4, "6D61-different": 4, "6D61-copies-differ": 4,
    "6D61-read-before-enter": 4,
    "one-copy-of-6D62": 5, "copies-of-6D62-differ": 5, "6D62-unrecognised": 5, "6D62-137-bytes": 5,
    "6D62-incomplete": 5, "other-without-hash": 5, "other-with-hash-of-other-bytes": 5,
    "other-with-upper-case-hash": 5,
    "no-open-for-write": 6, "open-by-hand": 6, "open-again-by-hand-after-open": 6, "length-reply-080D89": 6, "ping-after-open": 6,
    "close-0-after-open": 6, "mode-read-after-open": 6, "read-6D62-after-open": 6,
    "image-for-another-colour": 7, "factory-image-for-static-intent": 7, "static-image-for-factory-intent": 7,
    "image-135-bytes": 7, "image-137-bytes": 7,
    "image-as-list": None,
}


def _refused_case(name):
    case = CASES[name]
    model = KeyboardModel()
    if "before" in case:
        case["before"](model)
    intent = case.get("intent", INTENT_STATIC)
    model, session = _session(model, intent=intent, rgb=YELLOW if intent == INTENT_STATIC else None,
                              **case.get("options", {}))
    content = _prepare(session, model, skip=case.get("skip", ()), at=case.get("at"), stops=case.get("stops", ()))
    image = case.get("image")
    if image is None:
        image = fx.image_for(content if content is not None else trial.FACTORY_IMAGE, YELLOW)
    return model, session, image


@pytest.mark.parametrize("name", list(CASES))
def test_write_refused_when_a_condition_is_missing(name):
    model, session, image = _refused_case(name)
    sent = len(model.writes)
    condition = REFUSED_BY[name]
    with pytest.raises(Refused, match=f"condition {condition}:" if condition else "the image must be bytes"):
        session.write(image)
    assert model.writes_taken == 0
    assert _write_packets(model) == []
    assert len(model.writes) == sent
    assert session.write_handed is False


@pytest.mark.parametrize("which, reply", [
    pytest.param(-1, bytes.fromhex("000900080D89000000"), id="length-reply-080D89"),
    pytest.param(-1, bytes.fromhex("000901080D88000000"), id="length-status-1"),
    pytest.param(-1, None, id="length-unanswered"),
    pytest.param(-2, bytes.fromhex("000D01"), id="open-status-1"),
    pytest.param(-2, None, id="open-unanswered"),
])
def test_write_rechecks_the_replies_to_open_and_length(which, reply):
    """The routine does not trust open_for_write alone: it looks at the recorded replies itself."""
    model, session = _session()
    content = _prepare(session, model)
    session._recent[which][1] = reply
    with pytest.raises(Refused, match="condition 6:"):
        session.write(fx.image_for(content, YELLOW))
    assert model.writes_taken == 0
    assert session.write_handed is False


@pytest.mark.parametrize("position", range(136))
def test_write_refused_for_each_position_changed_by_one_bit(position):
    model, session = _session()
    content = _prepare(session, model)
    image = bytearray(fx.image_for(content, YELLOW))
    image[position] ^= 0x01
    with pytest.raises(Refused, match="condition 7:"):
        session.write(bytes(image))
    assert model.writes_taken == 0
    assert session.write_handed is False


def test_write_once_only():
    model, session, image, status = _write_ok()
    assert status == 0
    # the once-per-session latch is the guard that fires first
    with pytest.raises(Refused, match="^the write may be used once per session$"):
        session.write(image)
    assert model.writes_taken == 1
    assert len(_write_packets(model)) == 1


def test_write_once_only_with_the_latch_as_the_only_obstacle():
    # a first call refused before the hand-over leaves every condition holding (still open for
    # the write, nothing handed over): only the latch stands in the way of the second call
    model, session = _session()
    content = _prepare(session, model)
    with pytest.raises(Refused, match="condition 7:"):
        session.write(trial.static_image((255, 0, 0)))
    assert session.write_handed is False
    with pytest.raises(Refused, match="^the write may be used once per session$"):
        session.write(fx.image_for(content, YELLOW))
    assert model.writes_taken == 0
    assert _write_packets(model) == []


def test_write_once_only_after_reopening_for_the_write():
    # re-armed by a fresh open and length after the hand-over: still refused, nothing sent again
    model, session, image, status = _write_ok()
    assert status == 0
    session.open_for_write()
    sent = len(model.writes)
    with pytest.raises(Refused, match="^the write may be used once per session$"):
        session.write(image)
    assert len(model.writes) == sent
    assert model.writes_taken == 1
    assert len(_write_packets(model)) == 1


def test_write_once_only_after_a_failed_hid_write():
    model, session = _session()
    content = _prepare(session, model)
    image = fx.image_for(content, YELLOW)
    model.fail_write(0x06)
    assert session.write(image) is None
    assert session.write_handed is True
    with pytest.raises(Refused):
        session.write(image)
    assert len(_write_packets(model)) == 1
    assert model.writes_taken == 0


def test_write_once_only_after_an_error_from_the_hid_write():
    model, session = _session()
    content = _prepare(session, model)

    def broken(packet):
        if packet[2] == 0x06:
            raise OSError("write failed")
    model.on_write = broken
    assert session.write(fx.image_for(content, YELLOW)) is None
    assert session.write_handed is True
    model.on_write = None
    with pytest.raises(Refused):
        session.write(fx.image_for(content, YELLOW))
    assert model.writes_taken == 0


def test_write_once_only_after_a_stop_before_the_hand_over():
    model, session = _session()
    content = _prepare(session, model)
    model.queue_input(bytes.fromhex("000600"))
    with pytest.raises(Stop):
        session.write(fx.image_for(content, YELLOW))
    with pytest.raises(Refused):
        session.write(fx.image_for(content, YELLOW))
    assert model.writes_taken == 0


def test_hand_over_mark_before_device_write():
    model, session = _session()
    content = _prepare(session, model)
    seen = []
    model.on_write = lambda packet: seen.append((packet[2], session.write_handed))
    session.write(fx.image_for(content, YELLOW))
    assert seen == [(0x06, True)]


def test_write_status_is_returned():
    model, session = _session()
    content = _prepare(session, model)
    model.answer_status(0x06, 3)
    assert session.write(fx.image_for(content, YELLOW)) == 3
    assert session.disturbed is False


def test_write_without_reply_returns_none():
    model, session = _session()
    content = _prepare(session, model)
    model.drop_reply(0x06)
    assert session.write(fx.image_for(content, YELLOW)) is None
    assert model.writes_taken == 1
    assert session.disturbed is False
    assert model.reads[-1][1] == 5000


# Input from another program.

def _queue_before_write(model, session):
    model.queue_input(bytes.fromhex("001200"))


@pytest.mark.parametrize("arrange", [
    pytest.param(dict(before=lambda m: m.queue_input(bytes.fromhex("000200"))), id="queued-before-any-request"),
    pytest.param(dict(before=lambda m: m.foreign_reply_before(0x09)), id="foreign-reply-before-09"),
    pytest.param(dict(before=lambda m: m.foreign_reply_before(0x02)), id="foreign-reply-before-02"),
    pytest.param(dict(before=lambda m: m.duplicate_reply_before(0x09)), id="duplicate-reply-before-09"),
    pytest.param(dict(before=lambda m: m.duplicate_reply_before(0x09, after=4)), id="duplicate-reply-before-2c"),
    pytest.param(dict(before=lambda m: m.duplicate_reply_before(0x0D, after=4)), id="duplicate-reply-before-2b"),
    pytest.param(dict(before=lambda m: m.foreign_reply_before(0x02, bytes.fromhex("000500"))),
                 id="foreign-reply-other-command"),
    pytest.param(dict(at={"write": _queue_before_write}), id="queued-just-before-write"),
    pytest.param(dict(at={"effect1": lambda m, s: m.queue_input(bytes.fromhex("00FF"))}), id="queued-short-input"),
])
def test_foreign_input_stops_before_the_write(arrange):
    model = KeyboardModel()
    if "before" in arrange:
        arrange["before"](model)
    model, session = _session(model)
    with pytest.raises(Stop, match="another program is talking to the keyboard"):
        content = _prepare(session, model, at=arrange.get("at"))
        session.write(fx.image_for(content, YELLOW))
    assert model.writes_taken == 0
    assert session.write_handed is False
    assert session.disturbed is False


def test_foreign_input_caught_by_a_discard_after_the_open_refuses_the_write():
    model, session = _session()
    content = _prepare(session, model)
    model.queue_input(bytes.fromhex("000D00"))
    with pytest.raises(Stop, match="another program"):
        session.ping()
    with pytest.raises(Refused, match="input from another program was seen"):
        session.write(fx.image_for(content, YELLOW))
    assert model.writes_taken == 0
    assert session.write_handed is False


@pytest.mark.parametrize("arrange", [
    pytest.param(lambda m: m.queue_input(bytes.fromhex("000200")), id="queued"),
    pytest.param(lambda m: m.foreign_reply_before(0x09), id="foreign-reply"),
    pytest.param(lambda m: m.duplicate_reply_before(0x09), id="duplicate-reply"),
])
def test_foreign_input_in_phase_1_refuses_a_write_after_re_reads(arrange):
    model, session = _session()
    session.firmware()
    session.hand_back()
    session.enter()
    arrange(model)
    with pytest.raises(Stop, match="another program"):
        session.read_file(fx.FILE_LAYERS)
        session.read_file(fx.FILE_LAYERS)
    while model.read(1024, 1):                 # what is left over, so that the re-reads go through
        pass
    for resource in (fx.FILE_LAYERS, fx.FILE_LAYERS, fx.FILE_EFFECT, fx.FILE_EFFECT):
        copy = session.read_file(resource)
    session.open_for_write()
    with pytest.raises(Refused, match="input from another program was seen"):
        session.write(fx.image_for(copy.data, YELLOW))
    assert model.writes_taken == 0


def test_a_request_attempt_disarms_even_when_its_discard_raises():
    model, session = _session()
    content = _prepare(session, model)
    real_read = model.read

    def broken_read(size, timeout_ms):
        raise OSError("device gone")

    model.read = broken_read
    with pytest.raises(OSError):
        session.ping()
    model.read = real_read
    with pytest.raises(Refused, match="condition 6:"):
        session.write(fx.image_for(content, YELLOW))
    assert model.writes_taken == 0


@pytest.mark.parametrize("arrives_on", range(1, 17))
def test_input_on_any_of_16_reads_before_the_write_stops_it(arrives_on):
    model, session = _session()
    content = _prepare(session, model)
    real_read = model.read
    count = [0]

    def read(size, timeout_ms):
        count[0] += 1
        if count[0] == arrives_on:
            model.queue_input(bytes.fromhex("000200"))
        return real_read(size, timeout_ms)

    model.read = read
    with pytest.raises(Stop, match="another program"):
        session.write(fx.image_for(content, YELLOW))
    assert model.writes_taken == 0
    assert session.write_handed is False


def test_the_write_listens_16_reads_of_1_ms_first():
    model, session = _session()
    content = _prepare(session, model)
    reads_before = len(model.reads)
    session.write(fx.image_for(content, YELLOW))
    discard = model.reads[reads_before:-1]
    assert discard == [(1024, DISCARD_TIMEOUT_MS)] * 16
    assert model.writes_taken == 1


@pytest.mark.parametrize("image", [
    pytest.param(bytes([0x22, 0x00, 0x05]) + trial.FACTORY_IMAGE[3:], id="other-header"),
    pytest.param(trial.FACTORY_IMAGE[:50] + bytes([trial.FACTORY_IMAGE[50] ^ 1]) + trial.FACTORY_IMAGE[51:],
                 id="other-led-list"),
    pytest.param(bytes.fromhex("7E200100000001FE") + trial.FACTORY_IMAGE[8:], id="static-prefix-changed"),
])
def test_the_model_takes_only_the_two_proven_images(image):
    model, session = _session()
    _prepare(session, model)
    with pytest.raises(AssertionError, match="not one of the two proven images"):
        model.write(b"\x00" + WRITE_PREFIX + image + bytes(REPORT_LEN - 1 - len(WRITE_PREFIX) - len(image)))
    assert model.writes_taken == 0


def test_the_model_checks_the_image_before_a_failed_hid_write():
    model, session = _session()
    _prepare(session, model)
    model.fail_write(0x06)
    image = bytes([0x22, 0x00, 0x05]) + trial.FACTORY_IMAGE[3:]
    with pytest.raises(AssertionError, match="not one of the two proven images"):
        model.write(b"\x00" + WRITE_PREFIX + image + bytes(REPORT_LEN - 1 - len(WRITE_PREFIX) - len(image)))


def test_input_waiting_before_the_first_request_sends_nothing():
    model, session = _session()
    model.queue_input(bytes.fromhex("000200"))
    with pytest.raises(Stop, match="another program"):
        session.firmware()
    assert model.writes == []
    assert session.first_sent is False


def test_reply_to_another_command_stops():
    model, session = _session()
    model.foreign_reply_before(0x13, bytes.fromhex("001300"))
    model.foreign_reply_before(0x02, bytes.fromhex("001300"))
    with pytest.raises(Stop, match="another program"):
        session.request(GET_MODE)


def test_foreign_input_after_hand_over_is_disturbed():
    model, session = _session()
    content = _prepare(session, model)
    model.foreign_reply_before(0x06)
    assert session.write(fx.image_for(content, YELLOW)) is None
    assert session.disturbed is True
    assert model.writes_taken == 1


def test_duplicate_write_reply_is_disturbed_at_the_next_request():
    model, session = _session()
    content = _prepare(session, model)
    model.duplicate_reply_before(0x06)
    assert session.write(fx.image_for(content, YELLOW)) == 0
    assert session.disturbed is False
    with pytest.raises(Stop, match="another program"):
        session.close_handle_1()
    assert session.disturbed is True


def test_unexpected_reply_after_hand_over_is_disturbed():
    model, session, image, status = _write_ok()
    model.foreign_reply_before(0x05)
    with pytest.raises(Stop, match="another program"):
        session.close_handle_1()
    assert session.disturbed is True


# The stop flag and the deadline.

def test_should_stop_before_write():
    flag = {"stop": False}
    model, session = _session(should_stop=lambda: flag["stop"])
    content = _prepare(session, model)
    flag["stop"] = True
    sent = len(model.writes)
    with pytest.raises(Stop, match="^the app is closing$"):
        session.write(fx.image_for(content, YELLOW))
    with pytest.raises(Stop, match="^the app is closing$"):
        session.request(PING)
    assert len(model.writes) == sent
    assert model.writes_taken == 0
    assert session.write_handed is False


def test_should_stop_before_the_first_request_sends_nothing():
    model, session = _session(should_stop=lambda: True)
    with pytest.raises(Stop, match="the app is closing"):
        session.firmware()
    assert model.writes == []


def test_deadline_before_write():
    model, session = _session()
    content = _prepare(session, model)
    model.clock.advance(HAND_OVER_DEADLINE_S)
    sent = len(model.writes)
    with pytest.raises(Stop, match="took too long"):
        session.write(fx.image_for(content, YELLOW))
    with pytest.raises(Stop, match="took too long"):
        session.request(PING)
    assert len(model.writes) == sent
    assert model.writes_taken == 0


def test_deadline_counts_from_the_first_packet():
    model, session = _session()
    model.clock.advance(100)                       # time before the first packet does not count
    session.firmware()
    model.clock.advance(HAND_OVER_DEADLINE_S - 1)
    assert session.ping() is True
    model.clock.advance(1)
    with pytest.raises(Stop, match="took too long"):
        session.ping()


def test_after_hand_over_neither_is_looked_at():
    flag = {"stop": False}
    model, session = _session(should_stop=lambda: flag["stop"])
    content = _prepare(session, model)
    assert session.write(fx.image_for(content, YELLOW)) == 0
    flag["stop"] = True
    model.clock.advance(100)
    start = len(model.writes)
    assert session.ping() is True
    session.close_handle_1()
    copy = session.read_file(fx.FILE_EFFECT)
    assert copy.complete and copy.data == trial.static_image(YELLOW)
    assert _payloads(model, start) == _forms([PING, CLOSE_1, GET_MODE, CLOSE_1, OPEN_EFFECT, LENGTH, READ, CLOSE_1])


# The other steps.

def test_firmware_returns_the_version():
    _, session = _session()
    assert session.firmware() == "5.13.81"


def test_firmware_mismatch_names_the_version():
    model, session = _session()
    model.firmware = bytes.fromhex("050D5200")
    with pytest.raises(Stop, match="^firmware 5.13.81 needed, this keyboard has 5.13.82$"):
        session.firmware()


@pytest.mark.parametrize("arrange", [
    lambda m: m.drop_reply(0x02),
    lambda m: setattr(m, "firmware_status", 5),
])
def test_firmware_without_a_usable_reply_stops(arrange):
    model, session = _session()
    arrange(model)
    with pytest.raises(Stop):
        session.firmware()


def test_enter_stops_when_the_keyboard_stays_in_hardware_mode():
    model, session = _session()
    model.fall_back_to_hardware_after(0x01, after=1)     # the software mode set does not take
    session.hand_back()
    with pytest.raises(Stop, match="^the keyboard did not switch to app control$"):
        session.enter()


@pytest.mark.parametrize("command, after", [(0x05, 0), (0x05, 3), (0x01, 0), (0x02, 0), (0x02, 1)])
def test_hand_back_and_enter_stop_on_a_missing_reply(command, after):
    model, session = _session()
    model.drop_reply(command, after=after)
    with pytest.raises(Stop, match="^the keyboard did not answer$"):
        session.hand_back()
        session.enter()


def _entered():
    model, session = _session()
    session.firmware()
    session.hand_back()
    session.enter()
    return model, session


def test_read_file_reads_both_files():
    model, session = _entered()
    layers = session.read_file(fx.FILE_LAYERS)
    effect = session.read_file(fx.FILE_EFFECT)
    assert (layers.resource, layers.open_status, layers.length, layers.data, layers.complete) == (
        fx.FILE_LAYERS, 0, 8, fx.LAYER_LIST, True)
    assert (effect.open_status, effect.length, effect.data, effect.complete, effect.read_status) == (
        0, 136, trial.FACTORY_IMAGE, True, None)


def test_read_file_takes_only_the_two_files():
    model, session = _entered()
    sent = len(model.writes)
    with pytest.raises(Refused):
        session.read_file(0x6D60)
    assert len(model.writes) == sent


@pytest.mark.parametrize("command, after", [(0x02, 0), (0x05, 0), (0x0D, 0), (0x09, 0), (0x08, 0), (0x05, 1)])
def test_read_file_stops_on_a_missing_reply(command, after):
    model, session = _entered()
    model.drop_reply(command, after=after)
    with pytest.raises(Stop, match="^the keyboard did not answer$"):
        session.read_file(fx.FILE_EFFECT)


def test_read_file_stops_when_out_of_software_mode():
    model, session = _entered()
    model.mode = MODE_HARDWARE
    start = len(model.writes)
    with pytest.raises(Stop, match="^the keyboard did not switch to app control$"):
        session.read_file(fx.FILE_EFFECT)
    assert _payloads(model, start) == _forms([GET_MODE])


def test_read_file_open_status_3_twice_stops():
    model, session = _entered()
    model.answer_status(0x0D, 3)
    model.answer_status(0x0D, 3)
    start = len(model.writes)
    with pytest.raises(Stop, match="status 3"):
        session.read_file(fx.FILE_EFFECT)
    assert _payloads(model, start) == _forms([GET_MODE, CLOSE_1, OPEN_EFFECT, CLOSE_1, OPEN_EFFECT])


def test_read_file_records_a_refused_open():
    model, session = _entered()
    del model.files[fx.FILE_EFFECT]
    start = len(model.writes)
    copy = session.read_file(fx.FILE_EFFECT)
    assert (copy.open_status, copy.length, copy.data, copy.complete) == (1, None, None, False)
    assert _payloads(model, start) == _forms([GET_MODE, CLOSE_1, OPEN_EFFECT, CLOSE_1])


def test_read_file_records_a_refused_length():
    model, session = _entered()
    model.answer_status(0x09, 5)
    copy = session.read_file(fx.FILE_EFFECT)
    assert (copy.open_status, copy.length, copy.length_status, copy.complete) == (0, None, 5, False)


def test_read_file_records_a_refused_read():
    model, session = _entered()
    model.answer_status(0x08, 9)
    start = len(model.writes)
    copy = session.read_file(fx.FILE_EFFECT)
    assert (copy.length, copy.read_status, copy.complete) == (136, 9, False)
    assert _payloads(model, start) == _forms([GET_MODE, CLOSE_1, OPEN_EFFECT, LENGTH, READ, CLOSE_1])


def test_read_file_reads_a_long_file_in_chunks():
    model, session = _entered()
    long = bytes(range(256)) * 9                      # 2304 bytes: three reads of 1021
    model.set_file(fx.FILE_EFFECT, long)
    copy = session.read_file(fx.FILE_EFFECT)
    assert (copy.length, copy.data, copy.complete) == (2304, long, True)
    assert _payloads(model).count(READ) == 3


def test_read_file_does_not_read_a_huge_file():
    model, session = _entered()
    model.set_file(fx.FILE_EFFECT, bytes(5000))
    copy = session.read_file(fx.FILE_EFFECT)
    assert (copy.length, copy.data, copy.complete) == (5000, None, False)
    assert READ not in _payloads(model)


def test_ping_and_close_handle_1():
    model, session = _session()
    assert session.ping() is True
    model.drop_reply(0x12)
    assert session.ping() is False
    session.close_handle_1()
    model.drop_reply(0x05)
    with pytest.raises(Stop, match="the keyboard did not answer"):
        session.close_handle_1()


# Leave and close.

def test_leave_sends_every_step_without_replies():
    model, session = _entered()
    model.silent = True
    start = len(model.writes)
    session.leave()
    assert _payloads(model, start) == _forms(LEAVE)


def test_leave_sends_every_step_whatever_came_before():
    model, session = _entered()
    model.queue_input(*[bytes.fromhex("000200")] * 40)            # input that keeps coming
    for command in (0x05, 0x01, 0x02):
        model.fail_write(command)
    start = len(model.writes)
    session.leave()
    assert _payloads(model, start) == _forms(LEAVE)


def test_leave_ignores_the_stop_flag_and_the_deadline():
    model, session = _session(should_stop=lambda: True)
    session.leave()
    model.clock.advance(1000)
    session.leave()
    assert _payloads(model) == _forms(LEAVE * 2)


def test_leave_never_raises():
    model, session = _entered()

    def broken(*args):
        raise OSError("gone")
    model.read = broken
    start = len(model.writes)
    session.leave()
    assert _payloads(model, start) == _forms(LEAVE)

    model.write = broken
    session.leave()


def test_leave_skips_input_that_is_not_the_reply():
    model, session = _entered()
    model.foreign_reply_before(0x05)
    model.foreign_reply_before(0x01, bytes.fromhex("000100"))
    start = len(model.writes)
    session.leave()
    assert _payloads(model, start) == _forms(LEAVE)
    assert model.mode == MODE_HARDWARE


def test_close_closes_the_device_and_never_raises():
    model, session = _session()
    session.close()
    assert model.closed is True

    def broken():
        raise OSError("gone")
    model.close = broken
    session.close()


# Reads and notes.

def test_reads_never_use_a_time_out_below_1_ms():
    model, session = _session()

    def slow(packet):
        model.clock.advance(2.5 if packet[2] == 0x12 else 6.0 if packet[2] == 0x06 else 0)
    model.on_write = slow
    assert session.ping() is True                     # its reply waits 2.5 s after the send
    content = _prepare(session, model)
    assert session.write(fx.image_for(content, YELLOW)) == 0
    model.on_write = lambda packet: model.clock.advance(2.5)
    session.leave()
    timeouts = [timeout for _, timeout in model.reads]
    assert min(timeouts) >= 1
    assert all(isinstance(timeout, int) for timeout in timeouts)
    assert timeouts.count(DISCARD_TIMEOUT_MS) > 10
    assert all(size == REPORT_LEN - 1 for size, _ in model.reads)


class _Recorder:
    """The model, with every write and read written into `events` alongside the notes."""

    def __init__(self, model, events):
        self.model = model
        self.events = events
        self.clock = model.clock

    def write(self, packet):
        self.events.append("write")
        return self.model.write(packet)

    def read(self, size, timeout_ms):
        result = self.model.read(size, timeout_ms)
        self.events.append("wait" if timeout_ms > DISCARD_TIMEOUT_MS else "discard")
        return result

    def close(self):
        self.model.close()


def test_note_called_after_every_send_and_every_reply_wait():
    events = []
    model = KeyboardModel()
    recorder = _Recorder(model, events)
    session = EffectSession(recorder, in_len=REPORT_LEN, out_len=REPORT_LEN, intent=INTENT_STATIC, rgb=YELLOW,
                            clock=model.clock, note=lambda: events.append("note"))
    model.drop_reply(0x12)
    assert session.ping() is False                    # no reply: noted all the same
    content = _prepare(session, model)
    assert session.write(fx.image_for(content, YELLOW)) == 0
    session.leave()
    model.silent = True
    session.leave()
    for index, event in enumerate(events):
        if event in ("write", "wait"):
            assert events[index + 1] == "note", f"no note after event {index} ({event})"
    assert events.count("note") == events.count("write") + events.count("wait")
    assert events.count("write") == len(model.writes) == len(_payloads(model))
