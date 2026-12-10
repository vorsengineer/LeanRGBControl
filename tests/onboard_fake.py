"""A small model of a cabled device for the onboard survey tests.

It answers the packets the guard allows the way the design describes, and can be told to
misbehave once: drop, delay, cut or change the status of a reply, send a stray reply first,
fall back to hardware mode, or raise KeyboardInterrupt on a read or after a write. Closing a
handle that holds nothing answers `unbound_close_status` (0 unless a test sets it). Opening a
resource it does not have answers `missing_status` (1 unless a test sets it), `stuck_from`
makes every open from some point on answer 3, and `refuse_length` makes a resource open but
refuse to tell its length.
"""
from leanrgbcontrol import wire_bragi as wb

OPEN, LENGTH, READ, CLOSE = wb.CMD_OPEN_ENDPOINT, wb.CMD_HANDLE_LENGTH, wb.CMD_READ_HANDLE, wb.CMD_CLOSE_HANDLE
GET, SET, PING = wb.CMD_GET_PROPERTY, wb.CMD_SET_PROPERTY, wb.CMD_PING

STATUS_OK = 0
STATUS_MISSING = 1
STATUS_BUSY = 3
STATUS_UNSUPPORTED = 5


class FakeClock:
    """A clock that moves only when told to."""

    def __init__(self, now: float = 0.0):
        self.now = now

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


class FakeDevice:
    """write(packet), read(size, timeout_ms) and close(), as an open HID interface offers them.

    `report_len` is the input report length without the report id (64 or 1024); written
    packets must be `out_len` bytes (default `report_len + 1`) and start with report id 00.
    A read with nothing waiting advances `clock` by its time-out and returns []. A read with a
    time-out below 1 fails the test: the real HID library then waits for ever.
    """

    def __init__(self, *, report_len: int = 64, out_len: int | None = None, clock: FakeClock | None = None,
                 mode: int = wb.MODE_HARDWARE, resources: dict | None = None,
                 missing_status: int = STATUS_MISSING):
        self.report_len = report_len
        self.out_len = report_len + 1 if out_len is None else out_len
        self.clock = clock if clock is not None else FakeClock()
        self.mode = mode
        self.resources = dict(resources or {})      # resource number -> contents
        self.properties = {}                        # property -> value; 03 always answers the mode
        self.handles = {}                           # handle -> [resource, read position]
        self.reply_first_byte = 0x08
        self.broken = False                         # writes fail and reads raise, like a pulled cable
        self.writes = []                            # every packet written, as bytes
        self.reads = []                             # (size, timeout_ms) of every read
        self.closed = False
        self._waiting = []                          # input reports not yet read
        self._once = []                             # [kind, command, value, skip] misbehaviours
        self._late = None                           # a held reply, delivered before the next one
        self._fall_back_in = None
        self._interrupt_in = None
        self._interrupt_write_in = None
        self.unbound_close_status = STATUS_OK       # what closing a handle that holds nothing answers
        self._read_refused = {}                     # resource -> status answered to every read of it
        self._length_refused = {}                   # resource -> status answered to every length request for it
        self.missing_status = missing_status        # what opening a resource not in `resources` answers
        self._stuck_in = None                       # opens to go before every open answers 3

    # Misbehaviours. `command` None matches any request; `after` skips that many matches first.

    def drop_reply(self, command=None, *, after: int = 0) -> None:
        self._once.append(["drop", command, None, after])

    def delay_reply(self, command=None, *, after: int = 0) -> None:
        """Hold the reply and deliver it just before the reply to the next request."""
        self._once.append(["late", command, None, after])

    def cut_reply(self, command, size: int, *, after: int = 0) -> None:
        self._once.append(["cut", command, size, after])

    def answer_status(self, command, status: int, *, after: int = 0) -> None:
        """Answer `status` instead of acting on the request."""
        self._once.append(["status", command, status, after])

    def stray_reply(self, *replies, command=None, after: int = 0) -> None:
        """Deliver `replies` just before the reply to a request."""
        self._once.append(["stray", command, [bytes(reply) for reply in replies], after])

    def queue_input(self, *replies) -> None:
        """Input waiting to be read before anything is sent."""
        self._waiting.extend(self._padded(bytes(reply)) for reply in replies)

    def fall_back_after(self, requests: int) -> None:
        """Switch to hardware mode by itself after `requests` more requests."""
        self._fall_back_in = requests

    def interrupt_on_read(self, nth: int) -> None:
        """Raise KeyboardInterrupt on the `nth` read from now."""
        self._interrupt_in = nth

    def refuse_read(self, resource: int, status: int) -> None:
        """`resource` opens and announces its length, but every read of it is answered `status`."""
        self._read_refused[resource] = status

    def refuse_length(self, resource: int, status: int) -> None:
        """`resource` opens, but every length request for it is answered `status`."""
        self._length_refused[resource] = status

    def stuck_from(self, nth_open: int) -> None:
        """The `nth_open`-th open written from now (1 = the next one) and every later open answer 3.

        Whatever the mode, the handle, the resource or any close; a one-shot `answer_status` on
        an open still comes first.
        """
        self._stuck_in = nth_open

    def interrupt_after_write(self, nth: int) -> None:
        """Raise KeyboardInterrupt from the `nth` write from now, after the packet was taken in."""
        self._interrupt_write_in = nth

    # The HID interface.

    def write(self, packet) -> int:
        packet = bytes(packet)
        assert len(packet) == self.out_len, "packet is not one output report long"
        assert packet[0] == 0x00, "packet does not start with report id 00"
        if self.broken:
            return -1
        self.writes.append(packet)
        payload = packet[1:]
        command = payload[1]

        reply = self._answer(payload, command)
        for stray in self._take("stray", command) or []:
            self._waiting.append(self._padded(stray))
        if self._late is not None:
            self._waiting.append(self._late)
            self._late = None
        cut = self._take("cut", command)
        if cut is not None:
            reply = reply[:cut]
        if self._take("late", command) is not None:
            self._late = reply
        elif self._take("drop", command) is None:
            self._waiting.append(reply)

        if self._fall_back_in is not None:
            self._fall_back_in -= 1
            if self._fall_back_in <= 0:
                self.mode = wb.MODE_HARDWARE
                self._fall_back_in = None
        if self._interrupt_write_in is not None:
            self._interrupt_write_in -= 1
            if self._interrupt_write_in <= 0:
                self._interrupt_write_in = None
                raise KeyboardInterrupt
        return len(packet)

    def read(self, size: int, timeout_ms: int):
        if timeout_ms < 1:
            raise AssertionError("read with time-out 0 blocks for ever")
        self.reads.append((size, timeout_ms))
        if self._interrupt_in is not None:
            self._interrupt_in -= 1
            if self._interrupt_in <= 0:
                self._interrupt_in = None
                raise KeyboardInterrupt
        if self.broken:
            raise OSError("read failed")
        if self._waiting:
            return list(self._waiting.pop(0)[:size])
        self.clock.advance(timeout_ms / 1000)
        return []

    def close(self) -> None:
        self.closed = True

    # The device's rules.

    def _answer(self, payload: bytes, command: int) -> bytes:
        stuck = False
        if command == OPEN and self._stuck_in is not None:
            self._stuck_in -= 1
            stuck = self._stuck_in <= 0
        status = self._take("status", command)
        if status is not None:
            return self._reply(command, status)
        if stuck:
            return self._reply(command, STATUS_BUSY)
        if command == PING:
            return self._reply(command, STATUS_OK)
        if command == GET:
            prop = payload[2]
            if prop == wb.PROP_MODE:
                return self._reply(command, STATUS_OK, self.mode.to_bytes(2, "little"))
            if prop in self.properties:
                return self._reply(command, STATUS_OK, self.properties[prop].to_bytes(2, "little"))
            return self._reply(command, STATUS_UNSUPPORTED)
        if command == SET:                         # the guard lets only the mode through
            self.mode = payload[4]
            return self._reply(command, STATUS_OK)
        if command == CLOSE:
            if self.handles.pop(payload[3], None) is None:
                return self._reply(command, self.unbound_close_status)
            return self._reply(command, STATUS_OK)
        if self.mode != wb.MODE_SOFTWARE:
            return self._reply(command, STATUS_BUSY)
        handle = payload[2]
        if command == OPEN:
            resource = payload[3] | (payload[4] << 8)
            if handle in self.handles:
                return self._reply(command, STATUS_BUSY)
            if resource not in self.resources:
                return self._reply(command, self.missing_status)
            self.handles[handle] = [resource, 0]
            return self._reply(command, STATUS_OK)
        if handle not in self.handles:
            return self._reply(command, STATUS_MISSING)
        resource, position = self.handles[handle]
        contents = self.resources[resource]
        if command == LENGTH:
            if resource in self._length_refused:
                return self._reply(command, self._length_refused[resource])
            return self._reply(command, STATUS_OK, bytes(2) + len(contents).to_bytes(4, "little"))
        if command == READ:
            if resource in self._read_refused:
                return self._reply(command, self._read_refused[resource])
            chunk = contents[position:position + self.report_len - 3]
            self.handles[handle][1] = position + self.report_len - 3
            return self._reply(command, STATUS_OK, chunk)
        raise AssertionError("the fake has no rule for this command")

    def _reply(self, command: int, status: int, data: bytes = b"") -> bytes:
        return self._padded(bytes([self.reply_first_byte, command, status]) + data)

    def _padded(self, reply: bytes) -> bytes:
        return reply + bytes(self.report_len - len(reply))

    def _take(self, kind: str, command: int):
        """The value of the first matching misbehaviour of `kind` that is due, removing it; else None."""
        for entry in self._once:
            if entry[0] != kind or entry[1] not in (None, command):
                continue
            if entry[3] > 0:
                entry[3] -= 1
                return None
            self._once.remove(entry)
            return True if entry[2] is None else entry[2]
        return None
