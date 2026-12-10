"""Storing a lighting effect on the K100 RGB AIR (file 6D62), by cable only.

`EffectSession` is the only object in the app that holds the raw HID device for a store, and
its `write` is the only code path in the app that can send command 06 to handle 1.

- Its plain send lets through only the packets in `_TABLE` (the bytes after the report id),
  each followed only by 00 bytes; anything else, command 06 included, is refused before a
  byte is written.
- Its requests are strict: before each one, any input waiting stops the store; after it, the
  first input must be the reply (at least 3 bytes, byte 0 08 or 00, byte 1 the command), and
  anything else stops the store. Until the write packet is handed over, every request first
  looks at the stop flag and at the time since the first packet. Once input from another
  program has been seen, the session never writes.
- `write` sends one packet, once per session, and only when the session's own records show
  every condition of the single write routine (see `_write_refusal`). It marks the packet
  handed over before calling the device, so it is never sent again.
- `leave` sends the way back to hardware mode step by step, whatever happened before.

`run_effect` is the whole sequence of one click, from opening the interface to the leave: the
checks, the decision, at most one write, the read-back. It never raises; its `StoreResult`
says what was measured, never more favourably.

A read never uses a time-out below 1 ms: the HID library treats 0 as "wait for ever".
Nothing here logs, and no message carries packet or file contents.
"""
import math
import time
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from leanrgbcontrol import k100_effect as fx

REPORT_LEN = 1025
REQUEST_TIMEOUT_MS = 2000
WRITE_REPLY_TIMEOUT_MS = 5000
DISCARD_READS = 16
DISCARD_TIMEOUT_MS = 1
MAX_READS_PER_REQUEST = 3          # leave only; strict requests judge the first input
HAND_OVER_DEADLINE_S = 10
WRITE_PREFIX = bytes.fromhex("08060188000000")
INTENT_READ, INTENT_STATIC, INTENT_FACTORY = "read", "static", "factory"

QUIET_AFTER_SILENT_WRITE_S = 10    # nothing sent this long after a write without a reply
PINGS_AFTER_SILENT_WRITE = 3
PING_EVERY_S = 5
READ_BACK_LIMIT_S = 10             # the read-back's requests end this long after its first one
COPY_NAME = "keyboard-effect-{:%Y%m%d-%H%M%S}.bin"

# Verdicts of run_effect.
REFUSED = "refused"; NEEDS_CONFIRMATION = "needs confirmation"; ALREADY = "already holds"; READ = "read"
STORED = "stored"; UNCONFIRMED = "stored, not confirmed"; REJECTED = "refused by keyboard"
NOT_TAKEN = "not taken"; CHANGED = "changed"; NOT_VERIFIED = "not verified"

_GET_MODE = bytes.fromhex("08020300")
_GET_FIRMWARE = bytes.fromhex("08021300")
_PING = bytes.fromhex("0812")
_CLOSE_0 = bytes.fromhex("08050100")
_CLOSE_1 = bytes.fromhex("08050101")
_CLOSE_2 = bytes.fromhex("08050102")
_SET_SOFTWARE = bytes.fromhex("08010300020000")
_SET_HARDWARE = bytes.fromhex("08010300010000")
_OPEN_LAYERS = bytes.fromhex("080D01616D")
_OPEN_EFFECT = bytes.fromhex("080D01626D")
_LENGTH = bytes.fromhex("080901")
_READ = bytes.fromhex("080801")

# The plain send's table: nothing else ever reaches the keyboard through `_send`.
_TABLE = (_GET_MODE, _GET_FIRMWARE, _PING, _CLOSE_0, _CLOSE_1, _CLOSE_2, _SET_SOFTWARE, _SET_HARDWARE,
          _OPEN_LAYERS, _OPEN_EFFECT, _LENGTH, _READ)
_BY_FORM = {packet.rstrip(b"\x00"): packet for packet in _TABLE}   # without trailing zeros -> table row
_OPEN_FILE = {fx.FILE_LAYERS: _OPEN_LAYERS, fx.FILE_EFFECT: _OPEN_EFFECT}
_HAND_BACK = (_CLOSE_0, _CLOSE_1, _CLOSE_2, _SET_HARDWARE)
_ENTER = (_CLOSE_0, _CLOSE_1, _CLOSE_2, _SET_SOFTWARE)
_LEAVE = (_CLOSE_0, _CLOSE_1, _CLOSE_2, _SET_HARDWARE, _GET_MODE)

_REPLY_FIRST_BYTES = (0x08, 0x00)
_CMD_WRITE = WRITE_PREFIX[1]
_STATUS_OK = 0
_STATUS_BUSY = 3
_MODE_SOFTWARE = 2
_READ_LIMIT = 4096                 # a file announcing more is not read

_NO_ANSWER = "the keyboard did not answer"
_ANOTHER_PROGRAM = "another program is talking to the keyboard"
_CLOSING = "the app is closing"
_TOO_LONG = "the keyboard took too long; nothing was written"
_OUT_OF_TIME = "the keyboard took too long to be read"
_NO_APP_CONTROL = "the keyboard did not switch to app control"
_UNEXPECTED_SIZE = "its stored effect has an unexpected size"
_UNEXPECTED_REPORT_SIZE = "this keyboard's USB connection is not the one this app knows"
_INTERNAL_ERROR = "internal error"
_REFUSED_READ = "the keyboard refused to be read (status {})"
_INCOMPLETE = "the keyboard's answer was incomplete"
_TWO_ANSWERS = "the keyboard gave two different answers"
_PROFILE_DIFFERENT = "its profile is set up differently"
_CANNOT_REPLACE = "it holds an effect of a kind this app cannot replace"
_CHANGED_SINCE = "the keyboard's effect changed since you confirmed"
_NO_COPY = "could not save a copy of the keyboard's effect"
_UNKNOWN = "unknown"


class Refused(RuntimeError):
    """A packet not allowed, or a write whose conditions fail; nothing was written."""


class Stop(RuntimeError):
    """A stop rule fired; str(exc) is the plain reason for the user."""


@dataclass
class FileCopy:
    """One read of a file, as the keyboard gave it."""
    resource: int
    open_status: int | None = None
    length: int | None = None
    data: bytes | None = None
    complete: bool = False
    read_status: int | None = None     # the first non-zero read status, if any
    length_status: int | None = None   # the status of a length request that was refused, if one was


def _as_bytes(payload) -> bytes:
    if isinstance(payload, (bytes, bytearray)):
        return bytes(payload)
    if not isinstance(payload, (list, tuple)):
        raise Refused("a packet must be bytes or a list of byte values")
    if any(type(value) is not int or not 0 <= value <= 0xFF for value in payload):
        raise Refused("a packet must be bytes or a list of byte values")
    return bytes(payload)


def _table_row(payload) -> bytes:
    """The row of `_TABLE` that `payload` is, give or take trailing zeros; raises Refused if none."""
    data = _as_bytes(payload)
    if len(data) > REPORT_LEN - 1:
        raise Refused("a packet longer than one report")
    row = _BY_FORM.get(data.rstrip(b"\x00"))
    if row is None:
        raise Refused("a packet the store session does not send")
    return row


def _colour(rgb) -> tuple[int, int, int]:
    try:
        values = tuple(rgb)
    except TypeError:
        raise ValueError("a colour is three ints 0 to 255") from None
    if len(values) != 3 or any(type(value) is not int or not 0 <= value <= 0xFF for value in values):
        raise ValueError("a colour is three ints 0 to 255")
    return values


def _is_software_mode(reply) -> bool:
    return (reply is not None and len(reply) >= 5 and reply[2] == _STATUS_OK
            and reply[3] | (reply[4] << 8) == _MODE_SOFTWARE)


def _all_equal_complete(copies) -> bytes | None:
    """The content when there are at least two copies, all complete and equal; else None."""
    if len(copies) < 2 or not all(complete and data is not None for complete, data in copies):
        return None
    first = copies[0][1]
    if any(data != first for _, data in copies):
        return None
    return first


class EffectSession:
    """One store click's conversation with a cabled K100 RGB AIR.

    `device` has write(bytes) -> int, read(size, timeout_ms) -> list and close(). `intent` is
    INTENT_READ, INTENT_STATIC (with `rgb`) or INTENT_FACTORY; `replace_sha256` is the
    confirmation for replacing an effect stored by other software. `should_stop()` and the
    deadline are looked at before every request until the write packet is handed over;
    `note()` is called after every packet sent and after every wait for a reply.
    """

    def __init__(self, device, *, in_len: int, out_len: int, intent: str,
                 rgb: tuple[int, int, int] | None = None, replace_sha256: str | None = None,
                 should_stop=lambda: False, note=lambda: None, clock=time.monotonic):
        if type(in_len) is not int or type(out_len) is not int or in_len != REPORT_LEN or out_len != REPORT_LEN:
            raise ValueError("the store session needs reports of 1025 bytes")
        if intent not in (INTENT_READ, INTENT_STATIC, INTENT_FACTORY):
            raise ValueError("unknown intent")
        if intent == INTENT_STATIC:
            rgb = _colour(rgb)
        elif rgb is not None:
            raise ValueError("a colour is given only for a static colour")
        self._device = device
        self._in_len = in_len
        self._out_len = out_len
        self._intent = intent
        self._rgb = rgb
        self._replace_sha256 = replace_sha256
        self._should_stop = should_stop
        self._note = note
        self._clock = clock

        self._first_sent = False
        self._first_at = None              # clock at the first packet
        self._write_called = False
        self._write_handed = False
        self._disturbed = False
        self._foreign_seen = False         # input from another program was seen; never cleared
        self._limit_at = None              # clock after which no request may start (limit_requests)
        # The session's own records, from its own sends and the replies to them.
        self._firmware_ok = False
        self._software_set = False         # the last mode set was software mode
        self._mode_reads = 0               # mode reads since the last mode set
        self._mode_reads_ok = True         # every one of them answered 0002
        self._copies = {fx.FILE_LAYERS: [], fx.FILE_EFFECT: []}    # (complete, data) since the last mode set
        self._recent = []                  # [table row, reply] of the last two packets sent
        self._armed = False                # open_for_write succeeded and nothing was sent since

    @property
    def write_handed(self) -> bool:
        """True from the moment the write packet is passed to the device, also if that failed."""
        return self._write_handed

    @property
    def disturbed(self) -> bool:
        """Input that was not the awaited reply was seen after the hand-over."""
        return self._disturbed

    @property
    def first_sent(self) -> bool:
        """At least one packet was passed to the device."""
        return self._first_sent

    # Sending and reading.

    def _send(self, payload) -> None:
        """Write report id 00, a row of the table and zero padding; Stop when the HID write fails."""
        row = _table_row(payload)
        self._armed = False
        if row in (_SET_SOFTWARE, _SET_HARDWARE):
            self._software_set = row == _SET_SOFTWARE
            self._mode_reads = 0
            self._mode_reads_ok = True
            self._copies = {fx.FILE_LAYERS: [], fx.FILE_EFFECT: []}
        self._recent = (self._recent + [[row, None]])[-2:]
        packet = b"\x00" + row + bytes(self._out_len - 1 - len(row))
        if self._first_at is None:
            self._first_at = self._clock()
        self._first_sent = True
        try:
            written = self._device.write(packet)
        finally:
            self._note()
        if not isinstance(written, int) or written < 0:
            raise Stop(_NO_ANSWER)

    def _read(self, timeout_ms) -> bytes:
        size = self._in_len - 1
        return bytes(self._device.read(size, max(1, int(timeout_ms))))[:size]

    def _time_left_ms(self, since: float, total_ms: int) -> int:
        return int(total_ms - (self._clock() - since) * 1000)

    def _check_go_on(self) -> None:
        """Before the hand-over: the stop flag and the deadline."""
        if self._should_stop():
            raise Stop(_CLOSING)
        if self._first_at is not None and self._clock() - self._first_at > HAND_OVER_DEADLINE_S:
            raise Stop(_TOO_LONG)

    def _another_program(self) -> Stop:
        self._foreign_seen = True
        if self._write_handed:
            self._disturbed = True
        return Stop(_ANOTHER_PROGRAM)

    def _discard(self, *, strict: bool) -> None:
        """Read what waits, up to DISCARD_READS reads; strict: any input at all stops."""
        for _ in range(DISCARD_READS):
            if not self._read(DISCARD_TIMEOUT_MS):
                return
            if strict:
                raise self._another_program()

    def listen(self) -> None:
        """Zero tolerance: all DISCARD_READS reads of 1 ms; any input at all stops (Stop).

        Used just before the write, and after the read-back: after the hand-over the input
        also marks the session disturbed.
        """
        for _ in range(DISCARD_READS):
            if self._read(DISCARD_TIMEOUT_MS):
                raise self._another_program()

    def limit_requests(self, seconds: float) -> None:
        """From now on, requests end `seconds` from now: none starts later, no reply is awaited longer."""
        self._limit_at = self._clock() + seconds

    @staticmethod
    def _is_reply(reply: bytes, command: int) -> bool:
        return len(reply) >= 3 and reply[0] in _REPLY_FIRST_BYTES and reply[1] == command

    def _record_reply(self, row: bytes, reply: bytes | None) -> None:
        """Keep what the reply to `row` (None: none usable) says about the keyboard."""
        if self._recent and self._recent[-1][0] is row:
            self._recent[-1][1] = reply
        if row is _GET_FIRMWARE:
            self._firmware_ok = (reply is not None and len(reply) >= 7 and reply[2] == _STATUS_OK
                                 and reply[3:7] == fx.FIRMWARE)
        elif row is _GET_MODE:
            self._mode_reads += 1
            if not _is_software_mode(reply):
                self._mode_reads_ok = False

    def request(self, payload) -> bytes | None:
        """Send one packet of the table and return its reply; None when nothing came in time.

        Raises Refused for a packet not in the table (nothing sent) and Stop for the stop
        flag, the deadline (both until the hand-over) and any input that is not the reply.
        """
        row = _table_row(payload)
        self._armed = False                        # any request attempt disarms, even one that sends nothing
        if not self._write_handed:
            self._check_go_on()
        if self._limit_at is not None and self._clock() >= self._limit_at:
            raise Stop(_OUT_OF_TIME)
        self._discard(strict=True)
        self._send(row)
        sent_at = self._clock()
        wait_ms = self._time_left_ms(sent_at, REQUEST_TIMEOUT_MS)
        if self._limit_at is not None:
            wait_ms = min(wait_ms, int((self._limit_at - self._clock()) * 1000))
        try:
            reply = self._read(wait_ms)
        finally:
            self._note()
        if not reply:
            self._record_reply(row, None)
            return None
        if not self._is_reply(reply, row[1]):
            self._record_reply(row, None)
            raise self._another_program()
        self._record_reply(row, reply)
        return reply

    def _ask(self, row: bytes) -> bytes:
        reply = self.request(row)
        if reply is None:
            raise Stop(_NO_ANSWER)
        return reply

    # The steps.

    def firmware(self) -> str:
        """1a: the firmware version; "5.13.81", or Stop."""
        reply = self._ask(_GET_FIRMWARE)
        if reply[2] != _STATUS_OK or len(reply) < 7:
            raise Stop("firmware 5.13.81 needed; the keyboard did not tell its version")
        value = bytes(reply[3:7])
        if value != fx.FIRMWARE:
            raise Stop(f"firmware 5.13.81 needed, this keyboard has {fx.firmware_text(value)}")
        return fx.firmware_text(value)

    def hand_back(self) -> None:
        """1b: close handles 0, 1, 2 and set hardware mode; a reply to each (status not judged)."""
        for row in _HAND_BACK:
            self._ask(row)

    def enter(self) -> None:
        """1c to 1e: read the mode, close handles 0, 1, 2, set software mode, read the mode: 0002."""
        self._ask(_GET_MODE)
        for row in _ENTER:
            self._ask(row)
        if not _is_software_mode(self._ask(_GET_MODE)):
            raise Stop(_NO_APP_CONTROL)

    def read_file(self, resource: int) -> FileCopy:
        """One read of 6D61 or 6D62: mode read, close 1, open, length, read, close 1.

        Stop on a missing reply, a mode other than 0002 and an open answered status 3
        twice; another refusal ends the read and is recorded in the copy.
        """
        open_row = _OPEN_FILE.get(resource)
        if open_row is None:
            raise Refused("the store session reads only the layer list and the stored effect")
        copy = FileCopy(resource)
        if not _is_software_mode(self._ask(_GET_MODE)):
            raise Stop(_NO_APP_CONTROL)
        self._ask(_CLOSE_1)
        copy.open_status = self._open(open_row, "the keyboard refused to be read (status 3)")
        if copy.open_status == _STATUS_OK:
            self._read_contents(copy)
        self._ask(_CLOSE_1)
        self._copies[resource].append((copy.complete, copy.data))
        return copy

    def _open(self, open_row: bytes, twice_busy: str) -> int:
        """Open on handle 1; status 3 gets one close and one more open, status 3 again stops."""
        status = self._ask(open_row)[2]
        if status == _STATUS_BUSY:
            self._ask(_CLOSE_1)
            status = self._ask(open_row)[2]
            if status == _STATUS_BUSY:
                raise Stop(twice_busy)
        return status

    def _read_contents(self, copy: FileCopy) -> None:
        reply = self._ask(_LENGTH)
        if reply[2] != _STATUS_OK:
            copy.length_status = reply[2]
            return
        if len(reply) < 9:
            return
        length = int.from_bytes(reply[5:9], "little")
        copy.length = length
        if length > _READ_LIMIT:
            return
        size = self._in_len - 1
        data = bytearray()
        for _ in range(math.ceil(length / (size - 3)) + 1):
            if len(data) >= length:
                break
            reply = self._ask(_READ)
            if reply[2] != _STATUS_OK:
                copy.read_status = reply[2]
                break
            if len(reply) != size:
                break
            data += reply[3:3 + length - len(data)]
        copy.data = bytes(data)
        copy.complete = len(data) == length

    def open_for_write(self) -> None:
        """2a to 2c: close 1, open 6D62 on handle 1 (status 0), length (bytes 3..8 08 0D 88 00 00 00)."""
        self._ask(_CLOSE_1)
        status = self._open(_OPEN_EFFECT, "the keyboard refused to open its stored effect (status 3)")
        if status != _STATUS_OK:
            raise Stop(f"the keyboard refused to open its stored effect (status {status})")
        reply = self._ask(_LENGTH)
        if reply[2] != _STATUS_OK:
            raise Stop(f"the keyboard refused to be read (status {reply[2]})")
        if bytes(reply[3:9]) != fx.LENGTH_REPLY:
            raise Stop(_UNEXPECTED_SIZE)
        self._armed = True

    def ping(self) -> bool:
        """True when the ping was answered."""
        return self.request(_PING) is not None

    def close_handle_1(self) -> None:
        """Phase 3's first packet; Stop when unanswered."""
        self._ask(_CLOSE_1)

    # The single write routine.

    def _write_refusal(self, image: bytes) -> str | None:
        """Why the write may not be sent now, from the session's own records; None when it may."""
        # 0. No input from another program was ever seen in this session.
        if self._foreign_seen:
            return "condition 0: input from another program was seen"
        # 1. The intent allows writing; nothing was handed over before.
        if self._intent not in (INTENT_STATIC, INTENT_FACTORY):
            return "condition 1: this session only reads"
        if self._write_handed:
            return "condition 1: the write was already handed over"
        # 2. The firmware reply.
        if not self._firmware_ok:
            return "condition 2: the firmware was not confirmed"
        # 3. Software mode set last, and every mode read since answered 0002.
        if not (self._software_set and self._mode_reads >= 1 and self._mode_reads_ok):
            return "condition 3: software mode was not confirmed"
        # 4. Two complete equal copies of 6D61 since then, equal to the layer list.
        if _all_equal_complete(self._copies[fx.FILE_LAYERS]) != fx.LAYER_LIST:
            return "condition 4: the layer list was not confirmed"
        # 5. Two complete equal 136-byte copies of 6D62 since then, of a class that may be replaced.
        current = _all_equal_complete(self._copies[fx.FILE_EFFECT])
        if current is None or len(current) != fx.EFFECT_LENGTH:
            return "condition 5: the stored effect was not read twice alike"
        kind = fx.classify(current)[0]
        if kind == fx.OTHER:
            if self._replace_sha256 is None or self._replace_sha256 != fx.sha256_hex(current):
                return "condition 5: an effect from other software without a matching confirmation"
        elif kind not in (fx.FACTORY, fx.STATIC):
            return "condition 5: an effect of a kind this app cannot replace"
        # 6. The last two packets: open 6D62 on handle 1 (status 0), its length; nothing since.
        if not self._armed or len(self._recent) != 2:
            return "condition 6: the stored effect is not open for the write"
        (first, first_reply), (second, second_reply) = self._recent
        if not (first is _OPEN_EFFECT and first_reply is not None and first_reply[2] == _STATUS_OK
                and second is _LENGTH and second_reply is not None and second_reply[2] == _STATUS_OK
                and bytes(second_reply[3:9]) == fx.LENGTH_REPLY):
            return "condition 6: the stored effect is not open for the write"
        # 7. The image is, byte for byte, the image for the intent built from the content read.
        expected = fx.image_for(current, self._rgb if self._intent == INTENT_STATIC else None)
        if image != expected:
            return "condition 7: the image is not the one for this store"
        return None

    def write(self, image) -> int | None:
        """2d: write `image` to 6D62 in one packet, once; the write status, or None.

        Refused (nothing written) unless every condition holds; Stop (nothing written) for the
        stop flag, the deadline or input arriving during DISCARD_READS reads of 1 ms just
        before the packet. Once handed over, a failed HID write and a
        missing reply give None, and input other than the reply also sets `disturbed`.
        """
        if self._write_called:
            raise Refused("the write may be used once per session")
        self._write_called = True
        if not isinstance(image, (bytes, bytearray)):
            raise Refused("the image must be bytes")
        image = bytes(image)                       # a copy: what is checked is what is written
        refusal = self._write_refusal(image)
        if refusal is not None:
            raise Refused(f"write refused: {refusal}")
        self._check_go_on()
        self.listen()

        packet = WRITE_PREFIX + image
        packet = b"\x00" + packet + bytes(self._out_len - 1 - len(packet))
        self._armed = False
        self._recent = (self._recent + [[WRITE_PREFIX, None]])[-2:]
        self._first_sent = True
        self._write_handed = True                  # marked before the device is asked: never sent again
        handed_at = self._clock()
        try:
            written = self._device.write(packet)
        except Exception:
            written = -1
        finally:
            self._note()
        if not isinstance(written, int) or written < 0:
            return None
        try:
            reply = self._read(self._time_left_ms(handed_at, WRITE_REPLY_TIMEOUT_MS))
        finally:
            self._note()
        if not reply:
            return None
        if not self._is_reply(reply, _CMD_WRITE):
            self._disturbed = True
            return None
        return reply[2]

    # The way out.

    def leave(self) -> None:
        """Phase 4: close handles 0, 1, 2, set hardware mode, read the mode. Never raises.

        Every step is sent whatever came before; waiting input and replies are not judged; the
        stop flag and the deadline are not looked at.
        """
        for row in _LEAVE:
            try:
                self._discard(strict=False)
            except (Exception, KeyboardInterrupt, SystemExit):
                pass
            try:
                self._leave_step(row)
            except (Exception, KeyboardInterrupt, SystemExit):
                pass

    def _leave_step(self, row: bytes) -> None:
        self._send(row)
        sent_at = self._clock()
        reply = None
        try:
            for attempt in range(MAX_READS_PER_REQUEST):
                timeout_ms = self._time_left_ms(sent_at, REQUEST_TIMEOUT_MS)
                if attempt > 0 and timeout_ms < 1:
                    break                          # no time left after input that was not the reply
                got = self._read(timeout_ms)
                if not got:
                    break
                if self._is_reply(got, row[1]):
                    reply = got
                    break
        finally:
            self._note()
        self._record_reply(row, reply)

    def close(self) -> None:
        """Close the device. Never raises."""
        try:
            self._device.close()
        except Exception:
            pass


# The sequence of one click.

@dataclass
class StoreResult:
    """What one click did, as measured."""
    intent: str
    verdict: str
    written: bool = False            # the write packet was handed over
    write_status: int | None = None
    found: str | None = None         # note value from measurement ("RRGGBB", "factory", "other", "unrecognised", "unknown") or None
    reason: str | None = None        # plain reason for a refusal
    other_sha256: str | None = None  # SHA-256 of an OTHER content (verdict NEEDS_CONFIRMATION)
    copy_path: str | None = None
    first_sent: bool = False         # a packet reached the keyboard: the engine must put it back


@dataclass
class _Measured:
    """What the sequence learnt about the write; `sent` is set just before it is attempted."""
    sent: bytes | None = None
    before: bytes | None = None
    write_status: int | None = None
    after: bytes | None = None


def open_effect_device(path: bytes) -> tuple[object, int, int]:
    """(device, input report length, output report length) for the interface at `path`."""
    from leanrgbcontrol import hidutil

    in_len, out_len = hidutil.report_lengths(path)
    device = hidutil.open_path(path)
    return device, in_len, out_len


def classify_outcome(sent: bytes, before: bytes, write_status: int | None,
                     after: bytes | None, disturbed: bool) -> str:
    """The verdict of a store whose write packet was handed over."""
    if disturbed or after is None:
        return NOT_VERIFIED
    if after == sent:
        return STORED if write_status == _STATUS_OK else UNCONFIRMED
    if after == before:
        return REJECTED if write_status not in (_STATUS_OK, None) else NOT_TAKEN
    return CHANGED


def _close_device(device) -> None:
    try:
        device.close()
    except Exception:
        pass


def _check_copy(copy: FileCopy) -> None:
    """Stop with a plain reason unless the copy is complete (and 136 bytes for 6D62)."""
    for status in (copy.open_status, copy.length_status, copy.read_status):
        if status is not None and status != _STATUS_OK:
            raise Stop(_REFUSED_READ.format(status))
    if copy.resource == fx.FILE_EFFECT and copy.length is not None and copy.length != fx.EFFECT_LENGTH:
        raise Stop(_UNEXPECTED_SIZE)
    if not copy.complete or copy.data is None:
        raise Stop(_INCOMPLETE)


def _content(session: EffectSession, resource: int) -> bytes:
    """Read `resource` twice; the content when both copies are complete and equal, else Stop."""
    copies = []
    for _ in range(2):
        copy = session.read_file(resource)
        _check_copy(copy)
        copies.append(copy.data)
    if copies[0] != copies[1]:
        raise Stop(_TWO_ANSWERS)
    return copies[0]


def _save_copy(content: bytes, folder: Path, now) -> Path:
    """Save the keyboard's effect to a new file (making the folder if needed) and read it back;
    Stop when that fails."""
    try:
        Path(folder).mkdir(parents=True, exist_ok=True)
        path = Path(folder) / COPY_NAME.format(now())
        if path.exists():
            raise Stop(_NO_COPY)
        path.write_bytes(content)
        if path.read_bytes() != content:
            raise Stop(_NO_COPY)
    except OSError:
        raise Stop(_NO_COPY) from None
    return path


def _answers_again(session: EffectSession, note, sleep) -> bool:
    """After a write without a reply: quiet, then up to three pings 5 s apart; True when one is answered."""
    note()
    sleep(QUIET_AFTER_SILENT_WRITE_S)
    note()
    for attempt in range(PINGS_AFTER_SILENT_WRITE):
        if attempt:
            note()
            sleep(PING_EVERY_S)
            note()
        if session.ping():
            return True
    return False


def _read_back(session: EffectSession) -> bytes | None:
    """Phase 3: close handle 1, read 6D62 twice, then listen; the content when both copies are
    complete and equal and no input follows. All of it within READ_BACK_LIMIT_S of its start:
    what is not read by then counts as unreadable."""
    try:
        session.limit_requests(READ_BACK_LIMIT_S)
        session.close_handle_1()
        first = session.read_file(fx.FILE_EFFECT)
        if not first.complete or first.data is None:
            return None
        second = session.read_file(fx.FILE_EFFECT)
        if not second.complete or second.data != first.data:
            return None
        session.listen()                   # input after the last reply marks the session disturbed
        return first.data
    except Exception:
        return None


def _settle(result: StoreResult, measured: _Measured, disturbed: bool) -> None:
    """Verdict and note of a store whose write packet was handed over."""
    result.write_status = measured.write_status
    result.verdict = classify_outcome(measured.sent, measured.before, measured.write_status,
                                      measured.after, disturbed)
    shown = {STORED: measured.sent, UNCONFIRMED: measured.sent, REJECTED: measured.before,
             NOT_TAKEN: measured.before, CHANGED: measured.after}.get(result.verdict)
    result.found = fx.note_value(shown) if shown is not None else _UNKNOWN


def _sequence(session: EffectSession, result: StoreResult, measured: _Measured, *, intent: str, rgb,
              replace_sha256: str | None, copy_folder: Path, note, sleep, now) -> None:
    """Phases 1 to 3; sets the verdict on every path that returns, raises Stop or anything else otherwise."""
    session.firmware()
    session.hand_back()
    session.enter()
    if _content(session, fx.FILE_LAYERS) != fx.LAYER_LIST:
        raise Stop(_PROFILE_DIFFERENT)
    current = _content(session, fx.FILE_EFFECT)
    if len(current) != fx.EFFECT_LENGTH:
        raise Stop(_UNEXPECTED_SIZE)
    result.found = fx.note_value(current)
    kind = fx.classify(current)[0]
    if intent == INTENT_READ:
        result.verdict = READ
        return
    if kind == fx.UNRECOGNISED:
        raise Stop(_CANNOT_REPLACE)
    if kind == fx.OTHER:
        digest = fx.sha256_hex(current)
        if replace_sha256 is None:
            result.verdict = NEEDS_CONFIRMATION
            result.other_sha256 = digest
            return
        if replace_sha256 != digest:
            result.verdict = NEEDS_CONFIRMATION     # ask again, with the current fingerprint
            result.other_sha256 = digest
            result.reason = _CHANGED_SINCE
            return
    image = fx.image_for(current, rgb if intent == INTENT_STATIC else None)
    if image == current:
        result.verdict = ALREADY
        return
    if kind == fx.OTHER:
        result.copy_path = str(_save_copy(current, copy_folder, now))

    session.open_for_write()
    measured.before, measured.sent = current, image
    measured.write_status = session.write(image)
    if session.disturbed:
        _settle(result, measured, True)
        return
    if measured.write_status is None and not _answers_again(session, note, sleep):
        _settle(result, measured, session.disturbed)
        return
    measured.after = _read_back(session)
    _settle(result, measured, session.disturbed)


def run_effect(path: bytes, *, intent: str, rgb=None, replace_sha256: str | None = None,
               copy_folder: Path, should_stop=lambda: False, note=lambda: None,
               opener=open_effect_device, clock=time.monotonic, sleep=time.sleep,
               now=datetime.now) -> StoreResult:
    """One click on the cabled K100 RGB AIR: open, checks, decision, at most one write, read-back, leave.

    `intent` is INTENT_READ, INTENT_STATIC (with `rgb`, the colour after brightness; ignored
    for the other intents) or INTENT_FACTORY; `replace_sha256` confirms replacing an effect
    stored by other software. Never raises an Exception; KeyboardInterrupt and SystemExit
    pass through only before the write is handed over (after the leave), and after it give
    "not verified". `written` is the session's hand-over mark on every path; `first_sent`
    tells the caller to put the keyboard back.
    """
    result = StoreResult(intent=intent, verdict=REFUSED)
    try:
        device, in_len, out_len = opener(path)
    except Exception:
        result.reason = _NO_ANSWER
        return result
    if type(in_len) is not int or type(out_len) is not int or in_len != REPORT_LEN or out_len != REPORT_LEN:
        _close_device(device)
        result.reason = _UNEXPECTED_REPORT_SIZE
        return result
    try:
        session = EffectSession(device, in_len=in_len, out_len=out_len, intent=intent,
                                rgb=rgb if intent == INTENT_STATIC else None, replace_sha256=replace_sha256,
                                should_stop=should_stop, note=note, clock=clock)
    except Exception:
        _close_device(device)
        result.reason = _INTERNAL_ERROR
        return result

    measured = _Measured()
    try:
        _sequence(session, result, measured, intent=intent, rgb=rgb, replace_sha256=replace_sha256,
                  copy_folder=copy_folder, note=note, sleep=sleep, now=now)
    except BaseException as exc:
        if session.write_handed:
            # Once handed over, even KeyboardInterrupt or SystemExit gives a result, so the
            # caller learns that the keyboard was written to.
            measured.after = None
            _settle(result, measured, session.disturbed)
        elif isinstance(exc, Exception):
            result.verdict = REFUSED
            result.reason = str(exc) if isinstance(exc, Stop) else _INTERNAL_ERROR
        else:
            raise                                   # before the hand-over: the leave runs, then it goes on
    finally:
        if session.first_sent:
            session.leave()
        session.close()
        result.written = session.write_handed
        result.first_sent = session.first_sent
    return result
