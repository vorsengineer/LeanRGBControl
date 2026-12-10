"""One conversation with a cabled device: requests and replies, software mode, one resource.

Everything is written through a GuardedLink. A request is sent once; its reply is waited for
within REPLY_TIMEOUT_MS by the link's own read time-out, never by sleeping. The one request
that may be sent a second time is an open answered with status 3. Nothing here logs, and no
message carries packet or reply contents.

Ctrl+C reaches the session only as `interrupted()`, asked before every request outside the
leave sequence; the session does not change signal handling.
"""
import math
import time
from dataclasses import dataclass, field

from leanrgbcontrol import wire_bragi as wb
from leanrgbcontrol.onboard.guard import READ_HANDLE

REPLY_TIMEOUT_MS = 2000
PING_AFTER_S = 2.0
MAX_DISCARDS = 16          # waiting input reports thrown away before one request, at most
DISCARD_TIMEOUT_MS = 1     # never 0: the HID library treats 0 as "wait for ever"
MAX_READS_PER_REQUEST = 3

_TARGET = 0                # the device itself
_REPLY_FIRST_BYTES = (0x08, 0x00)
_STATUS_OK = 0
_STATUS_BUSY = 3
_HANDLES_TO_CLOSE = (0, 1, 2)


class Stop(RuntimeError):
    """A stop rule fired; str(exc) is the reason shown to whoever runs the tool."""


class ModeUnreadable(Stop):
    """The mode read at the start got no usable reply; nothing else was sent."""


@dataclass
class ResourceInfo:
    resource: int
    open_status: int | None = None        # None: no reply
    length_reply: bytes | None = None     # the whole reply to the length request, or None
    length: int | None = None             # None: unreadable
    close_status: int | None = None
    data: bytes | None = None             # None when contents were not read
    unreadable_status: int | None = None  # the status that refused the first read request, if one did
    complete: bool = False
    chunks: list = field(default_factory=list)   # (status, size) per read request; never the data
    note: str = ""
    copies_differ: bool = False                  # `read` stage: the second copy differs from `data`
    second_open_status: int | None = None        # `read` stage: the open and close of the second copy
    second_close_status: int | None = None
    control_open_status: int | None = None       # the control open's status, when a control ran
    control_close_status: int | None = None      # the status of the close after a control that opened


class Session:
    """`control`: a resource proven to exist on the device, opened to tell a resource that is not
    there from a stuck device when an open is answered with status 3 twice; None: no control."""

    def __init__(self, link, *, clock=time.monotonic, interrupted=lambda: False, control: int | None = None):
        self._link = link
        self._clock = clock
        self._interrupted = interrupted
        self._control = control
        self.last_visit = None         # the record the last _visit filled, set before its first request
        self._leaving = False
        self._last_request = None
        self._reentered = False
        self.reply_first_bytes = set()
        self.leave_unanswered = 0      # steps of the last leave sequence without a usable reply
        self.mode_at_start = None      # the mode enter() read first, kept when enter() then stops

    # Requests and replies

    def request(self, payload) -> bytes | None:
        """Discard waiting input, send `payload` once, and return the reply to it, or None.

        Outside the leave sequence: raises Stop("interrupted") when a stop was asked for, and
        returns None without sending when input keeps arriving past the discard limit.
        """
        if not self._leaving and self._interrupted():
            raise Stop("interrupted")
        for _ in range(MAX_DISCARDS):
            if not self._link.read(DISCARD_TIMEOUT_MS):
                break
        else:
            if not self._leaving:
                return None                                 # input keeps arriving: not sent
        self._link.send(payload)
        command = payload[1]
        sent_at = self._clock()
        self._last_request = sent_at
        timeout_ms = REPLY_TIMEOUT_MS
        for _ in range(MAX_READS_PER_REQUEST):
            reply = self._link.read(timeout_ms)
            if not reply:
                return None                                 # the wait has run out
            if len(reply) >= 3 and reply[0] in _REPLY_FIRST_BYTES and reply[1] == command:
                self.reply_first_bytes.add(reply[0])
                return reply
            timeout_ms = int((sent_at + REPLY_TIMEOUT_MS / 1000 - self._clock()) * 1000)
            if timeout_ms < 1:
                return None                                 # no time left: no read at all
        return None

    def get_property(self, prop: int) -> tuple[int | None, bytes]:
        """(status, whole reply); (None, b"") when no reply came."""
        reply = self.request(wb.read_property(_TARGET, prop))
        if reply is None:
            return None, b""
        return wb.reply_status(reply), reply

    def mode(self) -> int | None:
        _, reply = self.get_property(wb.PROP_MODE)
        return wb.reply_value(reply)

    # Entering and leaving software mode

    def enter(self) -> int:
        """Put the device in software mode; returns the mode read at the start.

        Raises ModeUnreadable when that first read gets no usable reply (nothing else was sent),
        and Stop when software mode cannot be confirmed after it was set.
        """
        start = self.mode()
        self.mode_at_start = start
        if start is None:
            raise ModeUnreadable("the mode could not be read; nothing else was sent")
        self._switch_to_software()
        return start

    def leave(self) -> int | None:
        """Close handles 0 to 2, set hardware mode, read the mode back. Every step runs; never raises.

        Returns the mode read back, or None when it could not be read. `leave_unanswered` counts
        the steps that got no usable reply. Interrupt requests are not looked at.
        """
        mode = None
        try:
            self._leaving = True
            self.leave_unanswered = 0
            steps = [(self.request, wb.close_handle(_TARGET, handle)) for handle in _HANDLES_TO_CLOSE]
            steps.append((self.request, wb.write_property(_TARGET, wb.PROP_MODE, wb.MODE_HARDWARE)))
            for step, payload in steps:
                if _shielded(step, payload) is None:
                    self.leave_unanswered += 1
            mode = _shielded(self.mode)
            if mode is None:
                self.leave_unanswered += 1
        except (Exception, KeyboardInterrupt):
            pass
        finally:
            self._leaving = False
        return mode

    def before_resource(self) -> None:
        """Ping if due, then make sure the device is still in software mode (one re-entry per run).

        A ping or mode read without a usable reply raises Stop; it is not a fall-back.
        """
        if self._last_request is not None and self._clock() - self._last_request > PING_AFTER_S:
            if self.request(wb.ping(_TARGET)) is None:
                raise Stop("no reply to a ping")
        mode = self.mode()
        if mode is None:
            raise Stop("no reply to a mode read")
        if mode == wb.MODE_SOFTWARE:
            return
        if self._reentered:
            raise Stop("the device left software mode a second time")
        self._reentered = True
        self._switch_to_software()

    def _switch_to_software(self) -> None:
        for handle in _HANDLES_TO_CLOSE:
            self.request(wb.close_handle(_TARGET, handle))
        self.request(wb.write_property(_TARGET, wb.PROP_MODE, wb.MODE_SOFTWARE))
        if self.mode() != wb.MODE_SOFTWARE:
            raise Stop("the device did not enter software mode")

    # One resource

    def probe(self, resource: int) -> ResourceInfo:
        """Close handle 1, open the resource, ask its length, close handle 1."""
        return self._visit(resource, limit=None)

    def read(self, resource: int, limit: int) -> ResourceInfo:
        """As probe, and read the contents when the length is between 1 and `limit`."""
        return self._visit(resource, limit=limit)

    def _visit(self, resource: int, limit: int | None) -> ResourceInfo:
        info = ResourceInfo(resource)
        self.last_visit = info
        self.request(wb.close_handle(_TARGET, READ_HANDLE))
        info.open_status = self._open(resource, info)
        if info.open_status == _STATUS_OK:
            info.length_reply = self.request(wb.handle_length(_TARGET, READ_HANDLE))
            info.length = wb.reply_length(info.length_reply)
            if info.length is None:
                info.note = "length unreadable"
            elif limit is not None:
                if 1 <= info.length <= limit:
                    self._read_contents(info)
                else:
                    info.note = "not read: length 0 or above the limit"
        close_reply = self.request(wb.close_handle(_TARGET, READ_HANDLE))
        info.close_status = None if close_reply is None else wb.reply_status(close_reply)
        return info

    def _open(self, resource: int, info: ResourceInfo) -> int | None:
        """Open `resource` on handle 1; status 3 gets one close and one more open. Raises Stop.

        When that also answers 3 and a control is set (and `resource` is not the control), the
        control is opened and closed on handle 1: both answering 0 records `resource` as not
        there and returns 3; anything else stops.
        """
        status = self._open_once(resource)
        if status == _STATUS_BUSY:
            self.request(wb.close_handle(_TARGET, READ_HANDLE))
            status = self._open_once(resource)
            if status == _STATUS_BUSY:
                if self._control is None or resource == self._control:
                    raise Stop("an open was answered with status 3 twice")
                return self._check_with_control(info)
        return status

    def _check_with_control(self, info: ResourceInfo) -> int:
        """Close handle 1, open the control on it and close it again; the statuses go on `info`."""
        c = f"{self._control:04X}"
        self.request(wb.close_handle(_TARGET, READ_HANDLE))
        status = self._open_once(self._control)
        info.control_open_status = status
        if status == _STATUS_OK:
            reply = self.request(wb.close_handle(_TARGET, READ_HANDLE))
            close_status = None if reply is None else wb.reply_status(reply)
            info.control_close_status = close_status
            if close_status == _STATUS_OK:
                info.note = f"not there: control {c} opened"
                return _STATUS_BUSY
            if close_status is None:
                raise Stop(f"the close after the control open of {c} got no reply")
            raise Stop(f"the close after the control open of {c} was answered with status {close_status}")
        twice = "an open was answered with status 3 twice, and the control open of"
        if status == _STATUS_BUSY:
            mode = self.mode()
            raise Stop(f"{twice} {c} also with status 3 "
                       f"(mode reads {mode if mode is not None else 'unreadable'})")
        if status is None:
            raise Stop(f"{twice} {c} got no reply")
        raise Stop(f"{twice} {c} was answered with status {status}")

    def _open_once(self, resource: int) -> int | None:
        reply = self.request(wb.open_resource(_TARGET, READ_HANDLE, resource))
        return None if reply is None else wb.reply_status(reply)

    def _read_contents(self, info: ResourceInfo) -> None:
        reply_size = self._link.in_len - 1
        chunk = reply_size - 3
        data = bytearray()
        for _ in range(math.ceil(info.length / chunk) + 1):
            if len(data) >= info.length:
                break
            reply = self.request(wb.read_handle(_TARGET, READ_HANDLE))
            if reply is None:
                info.note = "partial: no reply to a read"
                break
            status = wb.reply_status(reply)
            info.chunks.append((status, len(reply)))
            if status != _STATUS_OK and len(info.chunks) == 1:
                info.unreadable_status = status            # the first request refused: not readable, not partial
                info.note = f"not readable (status {status})"
                return
            if len(reply) != reply_size or status != _STATUS_OK:
                info.note = "partial: short reply or non-zero status"
                break
            data += reply[3:3 + info.length - len(data)]
            info.data = bytes(data)                 # kept after every chunk: a stop between chunks loses nothing
            info.complete = len(data) == info.length
        info.data = bytes(data)
        info.complete = len(data) == info.length
        if not info.complete and not info.note:
            info.note = "partial: read request limit reached"


def _shielded(step, *args):
    """Run one step of the leave sequence; any error or KeyboardInterrupt ends only that step."""
    try:
        return step(*args)
    except (Exception, KeyboardInterrupt):
        return None
