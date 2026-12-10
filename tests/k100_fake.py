"""A cabled K100 RGB AIR as the store session tests see it.

It answers as docs/PROTOCOLS.md 2.12 and 2.13 describe: replies begin 00; status in byte 2;
get property 03 answers the mode and 13 the firmware version; opening a file that does not
exist answers status 1; a length reply carries the low four bits of the length and 0D in
bytes 3 and 4 and the length (32 bits, low byte first) in bytes 5 to 8; a read gives data
from byte 3. Open, length, read and write in hardware mode answer status 3.

It is at least as strict as the keyboard is known to be, and fails the test (AssertionError)
on anything the store session must never send: a packet that is not one output report long
or does not start with report id 00; a device ID other than 08; command 07; a set property
other than the mode; a handle other than 0, 1 or 2; a write whose length field is not 136,
which carries anything after the 136 bytes, whose 136 bytes are not one of the two proven
images (checked against its own constants), or whose handle is not open on 6D62; a read with
a time-out below 1 ms (the HID library then waits for ever) or of another size than 1024.

`write_effect` decides what an accepted write does: "store" replaces the file with the 136
bytes sent, "ignore" leaves it, "garble" replaces it with other bytes of the same length,
"swap" stores the bytes with bytes 8 and 10 exchanged (red and blue of a static colour).
"""
import hashlib

from leanrgbcontrol.storetrial import images as trial

# The two proven images, independent of the app's own constants: factory header, or static
# prefix and B G R, then the known LED list (bytes 11 to 135).
PROVEN_FACTORY_HEADER = bytes.fromhex("22000304000001FFFFFFFF")
PROVEN_STATIC_PREFIX = bytes.fromhex("7E200100000001FF")
PROVEN_LIST_SHA256 = "5f110e210d64fab5e91bcbc4e53dc495e1c24d2103df329a091c36d153e11550"

REPORT_LEN = 1024                  # input and output reports are 1025 bytes with the report id

STATUS_OK = 0
STATUS_MISSING = 1
STATUS_BUSY = 3
STATUS_NO_SUCH_PROPERTY = 5
MODE_HARDWARE = 1
MODE_SOFTWARE = 2

SET, GET, CLOSE, WRITE, MORE, READ, LENGTH, OPEN, PING = 0x01, 0x02, 0x05, 0x06, 0x07, 0x08, 0x09, 0x0D, 0x12
PROP_MODE = 0x03
PROP_FIRMWARE = 0x13
HANDLES = (0, 1, 2)
FILE_LAYERS = 0x6D61
FILE_EFFECT = 0x6D62
WRITE_LENGTH = 136
WRITE_DATA_START = 7               # payload bytes 0 to 6: 08 06 handle and the 32-bit length

_NOTHING = object()                # no misbehaviour due


class FakeClock:
    """A clock that moves only when told to (or when a read waits for nothing)."""

    def __init__(self, now: float = 0.0):
        self.now = now

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


class KeyboardModel:
    """write(packet), read(size, timeout_ms) and close(), as an open HID interface offers them.

    Starts in hardware mode with handles 0, 1 and 2 empty, `6D61` holding the layer list and
    `6D62` the factory content. A read with nothing waiting advances `clock` by its time-out
    and returns []. `on_write(packet)`, when set, is called first for every packet written.
    `silent` True: nothing is answered at all.
    """

    def __init__(self, *, clock: FakeClock | None = None, mode: int = MODE_HARDWARE, files: dict | None = None):
        self.report_len = REPORT_LEN
        self.out_len = REPORT_LEN + 1
        self.clock = clock if clock is not None else FakeClock()
        self.mode = mode
        if files is None:
            files = {FILE_LAYERS: trial.LAYER_LIST, FILE_EFFECT: trial.FACTORY_IMAGE}
        self.files = {resource: bytes(data) for resource, data in files.items()}
        self.handles = {}                  # handle -> [resource, read position]
        self.firmware = bytes.fromhex("050D5100")
        self.firmware_status = STATUS_OK
        self.write_effect = "store"
        self.writes = []                   # every packet written, report id included
        self.writes_taken = 0              # write packets (06) that reached the model
        self.reads = []                    # (size, timeout_ms) of every read
        self.closed = False
        self.silent = False
        self.on_write = None
        self._waiting = []                 # input reports not yet read
        self._once = []                    # [kind, command, value, matches still to skip]

    # Misbehaviours, each once. `after` skips that many packets with `command` first.

    def drop_reply(self, command: int, *, after: int = 0) -> None:
        """The reply to the next packet with `command` never comes."""
        self._once.append(["drop", command, True, after])

    def answer_status(self, command: int, status: int, *, after: int = 0) -> None:
        """Answer `status` (no data) instead of acting on the next packet with `command`."""
        self._once.append(["status", command, status, after])

    def answer_data(self, command: int, data: bytes, *, after: int = 0) -> None:
        """Answer status 0 with `data` from byte 3 instead of acting on the next packet with `command`."""
        self._once.append(["data", command, bytes(data), after])

    def queue_input(self, *reports) -> None:
        """Input waiting to be read now, before anything else is answered."""
        self._waiting.extend(self._padded(bytes(report)) for report in reports)

    def foreign_reply_before(self, command: int, report: bytes | None = None, *, after: int = 0) -> None:
        """Before the reply to the next packet with `command`, input from another program arrives.

        By default a reply with the same command byte answered at another device ID
        (byte 0 `01`); `report` gives other bytes.
        """
        if report is None:
            report = bytes([0x01, command, STATUS_OK])
        self._once.append(["foreign", command, bytes(report), after])

    def duplicate_reply_before(self, command: int, *, after: int = 0) -> None:
        """Before the reply to the next packet with `command`, a copy of that same reply arrives.

        As when another program sent the same request just before: byte for byte the reply
        the session waits for, so only the input left over afterwards shows it.
        """
        self._once.append(["duplicate", command, True, after])

    def fail_write(self, command: int, *, after: int = 0) -> None:
        """The next packet with `command` is recorded in `writes` but not taken: write returns -1."""
        self._once.append(["fail", command, True, after])

    def set_file(self, resource: int, data: bytes) -> None:
        self.files[resource] = bytes(data)

    def fall_back_to_hardware_after(self, command: int, *, after: int = 0) -> None:
        """After answering the next packet with `command`, switch to hardware mode by itself."""
        self._once.append(["fall_back", command, True, after])

    # The HID interface.

    def write(self, packet) -> int:
        packet = bytes(packet)
        if self.on_write is not None:
            self.on_write(packet)
        assert len(packet) == self.out_len, "packet is not one output report long"
        assert packet[0] == 0x00, "packet does not start with report id 00"
        payload = packet[1:]
        assert payload[0] == 0x08, "device ID other than 08"
        command = payload[1]
        self.writes.append(packet)
        if command == WRITE:
            self._check_write_form(payload)        # also when the HID write is about to fail
        if self._take("fail", command) is not _NOTHING:
            return -1

        reply = self._answer(payload, command)
        foreign = self._take("foreign", command)
        if foreign is not _NOTHING:
            self._waiting.append(self._padded(foreign))
        if self._take("duplicate", command) is not _NOTHING:
            self._waiting.append(reply)
        if self._take("drop", command) is _NOTHING and not self.silent:
            self._waiting.append(reply)
        if self._take("fall_back", command) is not _NOTHING:
            self.mode = MODE_HARDWARE
        return len(packet)

    def read(self, size: int, timeout_ms: int) -> list:
        if not isinstance(timeout_ms, int) or timeout_ms < 1:
            raise AssertionError(f"read with time-out {timeout_ms!r}: below 1 ms blocks for ever")
        assert size == self.report_len, "read of another size than one input report"
        self.reads.append((size, timeout_ms))
        if self._waiting:
            return list(self._waiting.pop(0)[:size])
        self.clock.advance(timeout_ms / 1000)
        return []

    def close(self) -> None:
        self.closed = True

    # The keyboard's rules.

    def _answer(self, payload: bytes, command: int) -> bytes:
        if command == MORE:
            raise AssertionError("command 07 must never be sent")
        if command == WRITE:
            return self._answer_write(payload)
        status = self._take("status", command)
        if status is not _NOTHING:
            return self._reply(command, status)
        data = self._take("data", command)
        if data is not _NOTHING:
            return self._reply(command, STATUS_OK, data)
        if command == PING:
            return self._reply(command, STATUS_OK)
        if command == GET:
            return self._answer_get(payload[2], command)
        if command == SET:
            assert payload[2] == PROP_MODE and payload[3] == 0x00, "set property other than the mode"
            assert payload[4] in (MODE_HARDWARE, MODE_SOFTWARE) and not any(payload[5:]), "unknown mode"
            self.mode = payload[4]
            return self._reply(command, STATUS_OK)
        if command == CLOSE:
            assert payload[2] == 0x01 and payload[3] in HANDLES, "close of an unknown handle"
            self.handles.pop(payload[3], None)
            return self._reply(command, STATUS_OK)
        if command not in (OPEN, LENGTH, READ):
            raise AssertionError(f"the model has no rule for command {command:02X}")
        handle = payload[2]
        assert handle in HANDLES, "unknown handle"
        if self.mode != MODE_SOFTWARE:
            return self._reply(command, STATUS_BUSY)
        if command == OPEN:
            resource = payload[3] | (payload[4] << 8)
            if handle in self.handles:
                return self._reply(command, STATUS_BUSY)
            if resource not in self.files:
                return self._reply(command, STATUS_MISSING)
            self.handles[handle] = [resource, 0]
            return self._reply(command, STATUS_OK)
        if handle not in self.handles:
            return self._reply(command, STATUS_MISSING)
        resource, position = self.handles[handle]
        contents = self.files[resource]
        if command == LENGTH:
            length = len(contents)
            return self._reply(command, STATUS_OK, bytes([length & 0x0F, 0x0D]) + length.to_bytes(4, "little"))
        chunk_size = self.report_len - 3
        self.handles[handle][1] = position + chunk_size
        return self._reply(command, STATUS_OK, contents[position:position + chunk_size])

    def _answer_get(self, prop: int, command: int) -> bytes:
        if prop == PROP_MODE:
            return self._reply(command, STATUS_OK, self.mode.to_bytes(2, "little"))
        if prop == PROP_FIRMWARE:
            if self.firmware_status != STATUS_OK:
                return self._reply(command, self.firmware_status)
            return self._reply(command, STATUS_OK, self.firmware)
        return self._reply(command, STATUS_NO_SUCH_PROPERTY)

    @staticmethod
    def _check_write_form(payload: bytes) -> None:
        """The length field 136, nothing after the 136 bytes, and one of the two proven images."""
        length = int.from_bytes(payload[3:WRITE_DATA_START], "little")
        if length != WRITE_LENGTH:
            raise AssertionError(f"write with length field {length}, not {WRITE_LENGTH}")
        if any(payload[WRITE_DATA_START + WRITE_LENGTH:]):
            raise AssertionError("write carries bytes after the 136 bytes")
        image = bytes(payload[WRITE_DATA_START:WRITE_DATA_START + WRITE_LENGTH])
        if not (hashlib.sha256(image[11:]).hexdigest() == PROVEN_LIST_SHA256
                and (image[0:11] == PROVEN_FACTORY_HEADER or image[0:8] == PROVEN_STATIC_PREFIX)):
            raise AssertionError("write of 136 bytes that are not one of the two proven images")

    def _answer_write(self, payload: bytes) -> bytes:
        self._check_write_form(payload)
        bound = self.handles.get(payload[2])
        if bound is None or bound[0] != FILE_EFFECT:
            raise AssertionError(f"write to handle {payload[2]}, which is not open on 6D62")
        self.writes_taken += 1
        status = self._take("status", WRITE)
        if status is not _NOTHING:
            return self._reply(WRITE, status)
        if self.mode != MODE_SOFTWARE:
            return self._reply(WRITE, STATUS_BUSY)
        data = bytes(payload[WRITE_DATA_START:WRITE_DATA_START + WRITE_LENGTH])
        if self.write_effect == "store":
            self.files[FILE_EFFECT] = data
        elif self.write_effect == "garble":
            self.files[FILE_EFFECT] = bytes(byte ^ 0x5A for byte in data)
        elif self.write_effect == "swap":
            swapped = bytearray(data)
            swapped[8], swapped[10] = data[10], data[8]
            self.files[FILE_EFFECT] = bytes(swapped)
        elif self.write_effect != "ignore":
            raise AssertionError(f"unknown write_effect {self.write_effect!r}")
        return self._reply(WRITE, STATUS_OK)

    def _reply(self, command: int, status: int, data: bytes = b"") -> bytes:
        return self._padded(bytes([0x00, command, status]) + bytes(data))

    def _padded(self, report: bytes) -> bytes:
        return report[:self.report_len] + bytes(max(0, self.report_len - len(report)))

    def _take(self, kind: str, command: int):
        """The value of the first due misbehaviour of `kind` for `command`, removing it; else _NOTHING."""
        for entry in self._once:
            if entry[0] != kind or entry[1] != command:
                continue
            if entry[3] > 0:
                entry[3] -= 1
                return _NOTHING
            self._once.remove(entry)
            return entry[2]
        return _NOTHING
