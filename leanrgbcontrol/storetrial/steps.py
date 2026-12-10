"""The store trial's sequences: what each command sends, in which order, and what stops it.

Every command first asks the firmware version (get property 13) and sends nothing more unless
the reply is status 0 with `05 0D 51 00`. It then enters software mode through the session
and from there on always runs the leave sequence: after success, a stop rule, a refused
packet, an error from the link, a request to stop (Ctrl+C) and a defect in the tool alike.
The only path without leave: the mode read at the very start got no usable reply, so nothing
else was sent. A request that gets no reply stops the run before the write.

`store` and `restore` send at most one write packet, never a second time whatever happened,
and send nothing between the length request and the write. From the moment the write packet
is handed over to the end of the read-back, Ctrl+C is not acted on.

Nothing here writes to the device except through the session and its TrialLink, and nothing
here logs.
"""
import time
from dataclasses import dataclass, field
from typing import Callable

from leanrgbcontrol import wire_bragi as wb
from leanrgbcontrol.link import LinkError
from leanrgbcontrol.onboard.guard import READ_HANDLE, Refused
from leanrgbcontrol.onboard.session import DISCARD_TIMEOUT_MS, MAX_DISCARDS, ModeUnreadable, ResourceInfo, Stop
from leanrgbcontrol.storetrial import images
from leanrgbcontrol.storetrial.guard import WRITE_PREFIX

PROP_FIRMWARE = 0x13
FIRMWARE_VALUE = bytes.fromhex("050D5100")           # reply bytes 3..6: firmware 5.13.81
EFFECT_LENGTH_REPLY = bytes.fromhex("080D88000000")  # length reply bytes 3..8 for 6D62
READ_LIMIT = 4096
RUN_LIMIT_S = 300

WRITE_REPLY_TIMEOUT_MS = 5000
QUIET_AFTER_SILENT_WRITE_S = 10
PINGS_AFTER_SILENT_WRITE = 6
PING_EVERY_S = 5

STORED = "stored and verified"
STORED_UNCONFIRMED = "stored, write not confirmed"
REFUSED = "refused, nothing changed"
NOT_STORED = "not stored, file unchanged"
CHANGED = "changed, not as intended"
NOT_VERIFIED = "not verified"

INTERRUPTED = "interrupted"
_STATUS_OK = 0
_STATUS_BUSY = 3
_TARGET = 0                       # the device itself
_REPLY_FIRST_BYTES = (0x08, 0x00)
_CMD_WRITE = WRITE_PREFIX[1]
_MAX_WRITE_REPLY_READS = 16
_CAUGHT = (Stop, Refused, LinkError, OSError, KeyboardInterrupt)
_AFTER_HAND_OVER = (LinkError, OSError, KeyboardInterrupt)   # once the write is handed over: no reply, go on


class StopSwitch:
    """The session's `interrupted`: asks `is_set`, until `hold()` makes it answer False for good."""

    def __init__(self, is_set: Callable[[], bool]):
        self._is_set = is_set
        self._held = False

    def __call__(self) -> bool:
        return False if self._held else bool(self._is_set())

    def hold(self) -> None:
        self._held = True


@dataclass
class FileRead:
    """The two copies of one file read in a row."""
    resource: int
    first: ResourceInfo | None = None
    second: ResourceInfo | None = None

    @property
    def data(self) -> bytes | None:
        """The content when both copies are complete and equal; else None."""
        if self.first is None or self.second is None:
            return None
        if not (self.first.complete and self.second.complete):
            return None
        if self.first.data is None or self.first.data != self.second.data:
            return None
        return self.first.data


@dataclass
class TrialResult:
    command: str                                  # "check", "store", "restore"
    colour: tuple[int, int, int] | None = None
    firmware_reply: bytes = b""
    mode_before: int | None = None
    mode_after: int | None = None
    leave_unanswered: int | None = None           # None: the leave sequence did not run
    layers: FileRead | None = None                # 6D61
    before: FileRead | None = None                # 6D62 before any write (for check: the only read)
    effect_length_reply: bytes | None = None      # the length reply of step 4
    sent: bytes | None = None                     # the image this run was to write
    write_handed: bool = False
    write_status: int | None = None               # None: no reply
    after: FileRead | None = None
    outcome: str | None = None                    # one of the OUTCOME constants; None when no write was handed
    already_equal: bool = False
    stopped: str | None = None                    # why the run ended early, or None
    reply_first_bytes: list = field(default_factory=list)


def _name(resource: int) -> str:
    return f"file {resource:04X}"


def _reason(exc: BaseException) -> str:
    if isinstance(exc, KeyboardInterrupt) or (isinstance(exc, Stop) and str(exc) == INTERRUPTED):
        return INTERRUPTED
    if isinstance(exc, Stop):
        return str(exc)
    if isinstance(exc, Refused):
        return f"a packet was refused by the guard ({exc})"
    return f"the link to the device failed ({exc})"


def _any_reason(exc: BaseException) -> str:
    """As `_reason`, also for exceptions no stop rule expects."""
    if isinstance(exc, _CAUGHT):
        return _reason(exc)
    return f"internal error: {type(exc).__name__}"


class _Run:
    """One command's result, its start time, and the steps every command shares."""

    def __init__(self, session, command: str, clock):
        self.session = session
        self.result = TrialResult(command)
        self._clock = clock
        self._start = clock()

    def now(self) -> float:
        return self._clock()

    def check_time(self, what: str) -> None:
        if self._clock() - self._start >= RUN_LIMIT_S:
            raise Stop(f"the 5 minutes a run may take have passed; stopped before {what}")

    def firmware_matches(self) -> bool:
        """Ask the firmware version; False (with `stopped` set) unless it is the one this tool knows."""
        result = self.result
        try:
            status, reply = self.session.get_property(PROP_FIRMWARE)
        except _CAUGHT as exc:
            result.stopped = _reason(exc)
            return False
        except Exception as exc:
            result.stopped = f"internal error: {type(exc).__name__}"
            return False
        result.firmware_reply = reply
        if status is None:
            result.stopped = "firmware check: no reply to get property 13; nothing else was sent"
        elif status != _STATUS_OK:
            result.stopped = f"firmware check: get property 13 answered status {status}; nothing else was sent"
        elif reply[3:7] != FIRMWARE_VALUE:
            result.stopped = "firmware check: the version is not 5.13.81; nothing else was sent"
        return result.stopped is None

    def in_software_mode(self, body) -> None:
        """Enter software mode, run `body`, and leave again on every path once enter() has begun."""
        session, result = self.session, self.result
        must_leave = True
        try:
            try:
                result.mode_before = session.enter()
            except ModeUnreadable as exc:
                must_leave = False
                result.stopped = str(exc)
                return
            body()
        except _CAUGHT as exc:
            result.stopped = _reason(exc)
        except Exception as exc:
            result.stopped = f"internal error: {type(exc).__name__}"
        finally:
            if must_leave:
                result.mode_after = session.leave()
                result.leave_unanswered = session.leave_unanswered
                result.mode_before = session.mode_at_start

    def read_twice(self, copies: FileRead, *, timed: bool = True) -> FileRead:
        """Read `copies.resource` twice into `copies`, so a stop keeps what was read; returns `copies`.

        Stops (raises Stop) before a read when `timed` and the time limit has passed, and after
        a read in which a request got no reply. Statuses and contents are not judged here.
        """
        resource = copies.resource
        for which in ("first", "second"):
            if timed:
                self.check_time(f"the {which} copy of {_name(resource)}")
            self.session.before_resource()
            info = self.session.read(resource, READ_LIMIT)
            setattr(copies, which, info)
            missing = _unanswered(info)
            if missing is not None:
                raise Stop(f"{_name(resource)}, {which} copy: no reply to {missing}")
        return copies

    def finish(self) -> TrialResult:
        self.result.reply_first_bytes = sorted(self.session.reply_first_bytes)
        return self.result


def _unanswered(info: ResourceInfo) -> str | None:
    """The request of a file read that got no reply, or None when every request was answered."""
    if info.open_status is None:
        return "the open"
    if info.open_status == _STATUS_OK:
        if info.length_reply is None:
            return "the length request"
        if info.note.startswith("partial: no reply"):
            return "a read"
        if info.close_status is None:
            return "the close"
    return None


def run_check(session, *, clock=time.monotonic) -> TrialResult:
    """Read only: firmware check, enter, read 6D61 twice and 6D62 twice, leave.

    Unknown content and unequal copies are reported, not a reason to stop.
    """
    run = _Run(session, "check", clock)
    result = run.result
    if not run.firmware_matches():
        return run.finish()

    def body():
        result.layers = FileRead(images.FILE_LAYERS)
        run.read_twice(result.layers)
        result.before = FileRead(images.FILE_EFFECT)
        run.read_twice(result.before)

    run.in_software_mode(body)
    return run.finish()


# `store` and `restore`: one write.

def classify_outcome(sent: bytes, before: bytes | None, write_status: int | None, after: bytes | None) -> str:
    """The outcome of a run whose write packet was handed to the device.

    `after` is the read-back's content (`FileRead.data`): None when it was not readable,
    incomplete, the copies differ or it did not run. `write_status` None: no reply.
    """
    if after is None:
        return NOT_VERIFIED
    if after == sent:
        return STORED if write_status == _STATUS_OK else STORED_UNCONFIRMED
    if before is not None and after == before:
        return NOT_STORED if write_status in (_STATUS_OK, None) else REFUSED
    return CHANGED


def run_store(session, link, switch, rgb, *, save_before, clock=time.monotonic, sleep=time.sleep,
              on_handed: Callable[[], None] | None = None) -> TrialResult:
    """Write the static image for `rgb` (r, g, b) to 6D62 once, and read it back.

    `save_before(data)` saves the content read before the write (it may raise OSError);
    `link` is the TrialLink the session was built on, `switch` the session's StopSwitch.
    `on_handed()` is called once, right after the write packet was handed to the device and
    before the wait for its reply; what it raises is ignored.
    """
    sent = images.static_image(rgb)
    run = _Run(session, "store", clock)
    run.result.colour = rgb
    return _one_write(run, link, switch, sent, accept_length=None, save_before=save_before, sleep=sleep,
                      on_handed=on_handed)


def run_restore(session, link, switch, *, accept_length: int | None, save_before,
                clock=time.monotonic, sleep=time.sleep, on_handed: Callable[[], None] | None = None) -> TrialResult:
    """Write the factory image to 6D62 once, and read it back.

    6D62 may hold anything or be unreadable before; it must announce 136 bytes, or
    `accept_length` when whoever runs the tool gave that number. `on_handed` as for `run_store`.
    """
    run = _Run(session, "restore", clock)
    return _one_write(run, link, switch, images.FACTORY_IMAGE, accept_length=accept_length,
                      save_before=save_before, sleep=sleep, on_handed=on_handed)


def _one_write(run: _Run, link, switch, sent: bytes, *, accept_length, save_before, sleep,
               on_handed) -> TrialResult:
    result = run.result
    result.sent = sent
    if not run.firmware_matches():
        return run.finish()
    read_back = []                                   # the read-back's content, once it has run to the end

    def body():
        if not _prepare(run, sent, save_before=save_before, accept_length=accept_length):
            return                                   # already equal: nothing to write
        run.check_time("the write")
        replied, result.write_status = _write_once(run, link, switch, sent, on_handed)
        if not replied and not _answers_again(run.session, sleep):
            result.stopped = (f"no reply to the write and to {PINGS_AFTER_SILENT_WRITE} pings; "
                              "the read-back did not run")
            return
        read_back.append(_read_back(run))

    run.in_software_mode(body)
    result.write_handed = link.write_handed
    if result.write_handed:
        before = result.before.data if result.before is not None else None
        after = read_back[0] if read_back else None
        result.outcome = classify_outcome(sent, before, result.write_status, after)
    return run.finish()


def _prepare(run: _Run, sent: bytes, *, save_before, accept_length) -> bool:
    """Steps 2 to 4: the pre-reads, saving `before`, opening 6D62 and asking its length.

    Returns False when 6D62 already holds `sent`. Raises Stop for everything that must keep
    the write from being sent.
    """
    result = run.result
    store = result.command == "store"

    result.layers = FileRead(images.FILE_LAYERS)
    run.read_twice(result.layers)
    if result.layers.data != images.LAYER_LIST:
        raise Stop(f"{_name(images.FILE_LAYERS)} is not the expected layer list "
                   f"({_problem(result.layers)}): nothing written")

    result.before = FileRead(images.FILE_EFFECT)
    run.read_twice(result.before)
    before = result.before.data
    keep = before
    if keep is None and not store:                   # restore: save what was read, the first copy that has data
        for copy in (result.before.first, result.before.second):
            if copy is not None and copy.data is not None:
                keep = copy.data
                break
    if keep is not None:
        try:
            save_before(keep)
        except OSError as exc:
            raise Stop(f"before-6D62.bin could not be saved ({exc}): nothing written") from exc
    if store:
        if before is None:
            raise Stop(f"{_name(images.FILE_EFFECT)}: {_problem(result.before)}: nothing written")
        if images.classify(before)[0] == "unknown":
            raise Stop("unknown content in 6D62: nothing written")
    if before == sent:
        result.already_equal = True
        return False

    run.check_time(f"opening {_name(images.FILE_EFFECT)} for the write")
    session = run.session
    _ask(session, wb.close_handle(_TARGET, READ_HANDLE), "the close of handle 1")
    status = _open_effect(session)
    if status == _STATUS_BUSY:
        _ask(session, wb.close_handle(_TARGET, READ_HANDLE), "the close of handle 1")
        status = _open_effect(session)
        if status == _STATUS_BUSY:
            raise Stop("the open of 6D62 for the write was answered with status 3 twice: nothing written")
    if status != _STATUS_OK:
        raise Stop(f"the open of 6D62 for the write was answered with status {status}: nothing written")

    reply = _ask(session, wb.handle_length(_TARGET, READ_HANDLE), "the length request")
    result.effect_length_reply = reply
    status = wb.reply_status(reply)
    if status != _STATUS_OK:
        raise Stop(f"the length request of 6D62 was answered with status {status}: nothing written")
    if store:
        if bytes(reply[3:9]) != EFFECT_LENGTH_REPLY:
            raise Stop("the length reply of 6D62 is not 08 0D 88 00 00 00: nothing written")
    else:
        length = wb.reply_length(reply)
        if length is None:
            raise Stop("the length reply of 6D62 could not be read: nothing written")
        if length != images.IMAGE_LENGTH and length != accept_length:
            raise Stop(f"6D62 announces {length} bytes, not {images.IMAGE_LENGTH}: nothing written; "
                       f"to write it anyway, run again with --accept-length {length}")
    return True


def _ask(session, payload, what: str) -> bytes:
    """The reply to one request before the write; Stop when none came."""
    reply = session.request(payload)
    if reply is None:
        raise Stop(f"no reply to {what}: nothing written")
    return reply


def _open_effect(session) -> int:
    reply = _ask(session, wb.open_resource(_TARGET, READ_HANDLE, images.FILE_EFFECT), "the open of 6D62")
    return wb.reply_status(reply)


def _problem(copies: FileRead) -> str:
    """Why two copies of a file give no usable content, or that the content is not the expected one."""
    for which in ("first", "second"):
        info = getattr(copies, which)
        if info is None:
            return f"the {which} copy was not read"
        if info.open_status != _STATUS_OK:
            return f"the {which} copy's open was answered with status {info.open_status}"
        if info.length is None:
            return f"the {which} copy's length request was answered with status {wb.reply_status(info.length_reply)}"
        if info.unreadable_status is not None:
            return f"the {which} copy's read was answered with status {info.unreadable_status}"
        if not info.complete:
            return f"the {which} copy is incomplete ({info.note})"
    if copies.first.data != copies.second.data:
        return "the two copies differ"
    return "other content"


def _write_once(run: _Run, link, switch, sent: bytes, on_handed) -> tuple[bool, int | None]:
    """Step 5: send the write packet once and wait for its reply: (a reply came, its status).

    Raises Stop, with nothing handed to the device, on Ctrl+C, on input that keeps arriving
    and on a refusal by the guard. Once the packet is handed over nothing here sends again,
    and Ctrl+C is held off until the end of the run's read-back. `on_handed` is called once
    as soon as the packet is handed over (also when the HID call then failed), before the
    wait for the reply.
    """
    if switch():
        raise Stop(INTERRUPTED)
    for _ in range(MAX_DISCARDS):
        if not link.read(DISCARD_TIMEOUT_MS):
            break
    else:
        raise Stop("input kept arriving; the write was not sent")
    if switch():                                     # asked once more: Ctrl+C during the discards
        raise Stop(INTERRUPTED)
    switch.hold()
    failed_after_hand_over = False
    try:
        link.send(WRITE_PREFIX + sent)
    except Refused as exc:
        raise Stop(f"the guard refused the write packet ({exc}): nothing written") from exc
    except _AFTER_HAND_OVER:
        if not link.write_handed:
            raise
        failed_after_hand_over = True                # handed over, outcome unknown: go on without a reply
    finally:
        if link.write_handed:                        # on every path once the packet was handed over
            _tell(on_handed)
    if failed_after_hand_over:
        return False, None
    try:
        return _write_reply(run, link)
    except _AFTER_HAND_OVER:
        return False, None


def _tell(on_handed) -> None:
    """Call `on_handed`, if given; nothing it raises reaches the sequence."""
    if on_handed is None:
        return
    try:
        on_handed()
    except (Exception, KeyboardInterrupt):           # Ctrl+C too: it is not acted on after the hand-over
        pass


def _write_reply(run: _Run, link) -> tuple[bool, int | None]:
    """Read until WRITE_REPLY_TIMEOUT_MS after now; other input is discarded."""
    deadline = run.now() + WRITE_REPLY_TIMEOUT_MS / 1000
    timeout_ms = WRITE_REPLY_TIMEOUT_MS
    for _ in range(_MAX_WRITE_REPLY_READS):
        reply = link.read(timeout_ms)
        if not reply:
            break                                    # the wait has run out
        if len(reply) >= 3 and reply[0] in _REPLY_FIRST_BYTES and reply[1] == _CMD_WRITE:
            run.session.reply_first_bytes.add(reply[0])
            return True, reply[2]
        timeout_ms = int((deadline - run.now()) * 1000)
        if timeout_ms < 1:
            break                                    # no time left: no read at all
    return False, None


def _answers_again(session, sleep) -> bool:
    """After a write without reply: quiet time, then pings until one is answered."""
    sleep(QUIET_AFTER_SILENT_WRITE_S)
    for attempt in range(PINGS_AFTER_SILENT_WRITE):
        if session.request(wb.ping(_TARGET)) is not None:
            return True
        if attempt < PINGS_AFTER_SILENT_WRITE - 1:
            sleep(PING_EVERY_S)
    return False


def _read_back(run: _Run) -> bytes | None:
    """Steps 6 and 7: close handle 1, read 6D62 twice. None, with `stopped` set, if anything failed."""
    result = run.result
    try:
        run.session.request(wb.close_handle(_TARGET, READ_HANDLE))      # status and reply not judged
        result.after = FileRead(images.FILE_EFFECT)
        run.read_twice(result.after, timed=False)
        return result.after.data
    except (Exception, KeyboardInterrupt) as exc:
        result.stopped = f"read-back: {_any_reason(exc)}"
        return None
