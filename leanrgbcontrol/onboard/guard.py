"""The one place that decides what may be written to a device during the survey.

Only these packets (the bytes after the report id) pass, each followed only by `00` bytes:

    08 02 pp 00              get property pp (00 to FF)
    08 12                    ping
    08 0D 01 lo hi           open resource hi lo on handle 1 (at most MAX_RESOURCE and not in
                             NEVER_OPEN, or one of LISTED_FILES)
    08 09 01                 length of what handle 1 holds
    08 08 01                 read the next chunk from handle 1
    08 05 01 hh              close handle hh (0, 1 or 2)
    08 01 03 00 02 00 00     set mode to software
    08 01 03 00 01 00 00     set mode to hardware

A packet may come with or without its zero padding, but the bytes that say what is acted on
must be present; only trailing `00` bytes may be absent. Nothing here logs packet contents.
"""
from leanrgbcontrol.link import LinkError

MAX_RESOURCE = 0x00FF
NEVER_OPEN = frozenset({0x03, 0x05, 0x06, 0x12, 0x14, 0x24, 0x35, 0x3B, 0x3C})
# The only resources above MAX_RESOURCE that may be opened: the six files the K100 RGB AIR's own
# directory (resource 11) lists, observed 2026-12-02. Fixed here; nothing can add to it.
LISTED_FILES = frozenset({0x6D60, 0x6D61, 0x6D62, 0x6D63, 0x6D64, 0x6D65})
READ_HANDLE = 1
MIN_READ_TIMEOUT_MS = 1        # a time-out of 0 makes the HID library wait for ever

_DEVICE_ID = 0x08
_CMD_SET_PROPERTY = 0x01
_CMD_GET_PROPERTY = 0x02
_CMD_CLOSE_HANDLE = 0x05
_CMD_READ_HANDLE = 0x08
_CMD_HANDLE_LENGTH = 0x09
_CMD_OPEN = 0x0D
_CMD_PING = 0x12
_CLOSEABLE_HANDLES = (0, 1, 2)
_SET_MODE_SOFTWARE = b"\x08\x01\x03\x00\x02\x00\x00"
_SET_MODE_HARDWARE = b"\x08\x01\x03\x00\x01\x00\x00"


class Refused(RuntimeError):
    """A packet is not one of the allowed forms; nothing was written."""


def _as_bytes(payload) -> bytes:
    if isinstance(payload, (bytes, bytearray)):
        return bytes(payload)
    if not isinstance(payload, list):
        raise Refused("payload is not bytes, bytearray or a list of ints")
    for value in payload:
        if type(value) is not int or not 0 <= value <= 0xFF:
            raise Refused("payload holds a value that is not a byte")
    return bytes(payload)


def _refused(data: bytes) -> Refused:
    shown = " ".join(f"{byte:02x}" for byte in data[:2])
    return Refused(f"packet not allowed: {shown or '(empty)'}")


def _form_length(data: bytes) -> int:
    """Number of leading bytes taken by the allowed form `data` starts with; raises Refused if none.

    Every byte after the returned length must be 00, which `check` verifies.
    """
    if len(data) < 2 or data[0] != _DEVICE_ID:
        raise _refused(data)
    command = data[1]
    size = len(data)

    if command == _CMD_PING:
        return 2

    if command == _CMD_GET_PROPERTY and size >= 3:
        return 3                                   # 08 02 pp; the 00 after pp is checked as padding

    if command == _CMD_OPEN and size >= 4 and data[2] == READ_HANDLE:
        resource = data[3] | ((data[4] if size >= 5 else 0) << 8)
        if (resource <= MAX_RESOURCE and resource not in NEVER_OPEN) or resource in LISTED_FILES:
            return min(size, 5)

    if command == _CMD_HANDLE_LENGTH and size >= 3 and data[2] == READ_HANDLE:
        return 3

    if command == _CMD_READ_HANDLE and size >= 3 and data[2] == READ_HANDLE:
        return 3

    if command == _CMD_CLOSE_HANDLE and size >= 4 and data[2] == 0x01 and data[3] in _CLOSEABLE_HANDLES:
        return 4

    if command == _CMD_SET_PROPERTY and size >= 7 and data[:7] in (_SET_MODE_SOFTWARE, _SET_MODE_HARDWARE):
        return 7

    raise _refused(data)


def check(payload) -> None:
    """Raise Refused unless `payload` is exactly one allowed form followed only by 00 bytes."""
    data = _as_bytes(payload)
    used = _form_length(data)
    if any(data[used:]):
        raise _refused(data)


class GuardedLink:
    """An open HID interface that writes only packets `check` allows.

    `device` has write(bytes) -> int, read(size, timeout_ms) and close().
    `in_len` and `out_len` include the report-id byte.
    """

    def __init__(self, device, *, in_len: int, out_len: int):
        self._device = device
        self._in_len = in_len
        self._out_len = out_len

    @property
    def in_len(self) -> int:
        return self._in_len

    @property
    def out_len(self) -> int:
        return self._out_len

    def send(self, payload) -> None:
        """Write report id 00, the payload and zero padding to `out_len`, if the guard allows it."""
        data = _as_bytes(payload)                  # an immutable copy: what is checked is what is written
        check(data)
        if 1 + len(data) > self.out_len:
            raise Refused(f"packet of {1 + len(data)} bytes exceeds report length {self.out_len}")
        packet = bytes([0x00]) + data + bytes(self.out_len - 1 - len(data))
        if self._device.write(packet) < 0:
            raise LinkError("HID write failed")

    def read(self, timeout_ms: int) -> bytes:
        """Read one input report of at most `in_len - 1` bytes; b"" when the time-out passes.

        The device is never asked with a time-out below 1 ms: the HID library treats 0 as
        "wait for ever".
        """
        size = self.in_len - 1
        return bytes(self._device.read(size, max(MIN_READ_TIMEOUT_MS, int(timeout_ms))))[:size]

    def close(self) -> None:
        self._device.close()
