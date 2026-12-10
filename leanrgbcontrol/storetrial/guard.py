"""The one place that decides what the store trial may write to the K100 RGB AIR.

Only these packets (the bytes after the report id) pass, each followed only by `00` bytes:

    08 02 pp 00              get property pp: 03 (mode) or 13 (firmware version)
    08 12                    ping
    08 0D 01 61 6D           open 6D61 on handle 1
    08 0D 01 62 6D           open 6D62 on handle 1
    08 09 01                 length of what handle 1 holds
    08 08 01                 read the next chunk from handle 1
    08 05 01 hh              close handle hh (0, 1 or 2)
    08 01 03 00 02 00 00     set mode to software
    08 01 03 00 01 00 00     set mode to hardware
    08 06 01 88 00 00 00 +   write 136 bytes to handle 1: the run's image, byte for byte
      image

The write passes only when the guard holds an image, handle 1 was last opened on 6D62 with no
close of handle 1, other open or mode set since, and no write has passed before: at most one
write packet per guard. A packet may come with or without its zero padding; only trailing `00`
bytes may be absent. Nothing here logs packet contents.
"""
from leanrgbcontrol.link import LinkError
from leanrgbcontrol.onboard.guard import MIN_READ_TIMEOUT_MS, Refused
from leanrgbcontrol.storetrial import images

WRITE_PREFIX = bytes.fromhex("08060188000000")    # device, command 06, handle 1, length 136 as 32 bits

_DEVICE_ID = 0x08
_CMD_GET_PROPERTY = 0x02
_CMD_PING = 0x12
_CMD_HANDLE_LENGTH = 0x09
_CMD_READ_HANDLE = 0x08
_CMD_CLOSE_HANDLE = 0x05
_CMD_WRITE = 0x06
_READABLE_PROPERTIES = (0x03, 0x13)
_HANDLE = 0x01
_CLOSEABLE_HANDLES = (0, 1, 2)
_OPEN_LAYERS = bytes([0x08, 0x0D, _HANDLE, images.FILE_LAYERS & 0xFF, images.FILE_LAYERS >> 8])
_OPEN_EFFECT = bytes([0x08, 0x0D, _HANDLE, images.FILE_EFFECT & 0xFF, images.FILE_EFFECT >> 8])
_SET_MODE_SOFTWARE = bytes([0x08, 0x01, 0x03, 0x00, 0x02, 0x00, 0x00])
_SET_MODE_HARDWARE = bytes([0x08, 0x01, 0x03, 0x00, 0x01, 0x00, 0x00])

# What a packet that passes does to the guard's state.
_KEEP = "keep"
_ON_EFFECT = "on-effect"          # handle 1 is now on 6D62
_OFF_EFFECT = "off-effect"        # handle 1 is no longer (known to be) on 6D62
_WRITE = "write"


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


def _form(data: bytes) -> tuple[int, str]:
    """(bytes taken by the allowed form `data` starts with, its effect); raises Refused if none."""
    if len(data) < 2 or data[0] != _DEVICE_ID:
        raise _refused(data)
    command = data[1]
    size = len(data)

    if command == _CMD_PING:
        return 2, _KEEP
    if command == _CMD_GET_PROPERTY and size >= 3 and data[2] in _READABLE_PROPERTIES:
        return 3, _KEEP                           # 08 02 pp; the 00 after pp is checked as padding
    if data[:5] == _OPEN_EFFECT:
        return 5, _ON_EFFECT
    if data[:5] == _OPEN_LAYERS:
        return 5, _OFF_EFFECT
    if command in (_CMD_HANDLE_LENGTH, _CMD_READ_HANDLE) and size >= 3 and data[2] == _HANDLE:
        return 3, _KEEP
    if command == _CMD_CLOSE_HANDLE and size >= 4 and data[2] == 0x01 and data[3] in _CLOSEABLE_HANDLES:
        return 4, (_OFF_EFFECT if data[3] == _HANDLE else _KEEP)
    if data[:7] in (_SET_MODE_SOFTWARE, _SET_MODE_HARDWARE):
        return 7, _OFF_EFFECT
    if command == _CMD_WRITE and data[:7] == WRITE_PREFIX and size >= 7 + images.IMAGE_LENGTH:
        return 7 + images.IMAGE_LENGTH, _WRITE
    raise _refused(data)


class TrialLink:
    """An open HID interface that writes only the trial's packets, and the run's image at most once.

    `device` has write(bytes) -> int, read(size, timeout_ms) and close().
    `in_len` and `out_len` include the report-id byte. With `image` None no write can pass;
    otherwise `image` must be the factory image or a static image (ValueError if not).
    """

    def __init__(self, device, *, in_len: int, out_len: int, image: bytes | None):
        if image is not None and not (isinstance(image, (bytes, bytearray))
                                      and images.is_allowed_image(image)):
            raise ValueError("the guard takes only the factory image or a static image")
        self._device = device
        self._in_len = in_len
        self._out_len = out_len
        self._image = None if image is None else bytes(image)   # a copy: the caller cannot change it
        self._on_effect = False
        self._write_passed = False
        self._write_handed = False

    @property
    def in_len(self) -> int:
        return self._in_len

    @property
    def out_len(self) -> int:
        return self._out_len

    @property
    def write_handed(self) -> bool:
        """True from the moment the write packet is handed to the device, even if that failed."""
        return self._write_handed

    def send(self, payload) -> None:
        """Write report id 00, the payload and zero padding to `out_len`, if the guard allows it."""
        data = _as_bytes(payload)                  # an immutable copy: what is checked is what is written
        if 1 + len(data) > self.out_len:
            raise Refused(f"packet of {1 + len(data)} bytes exceeds report length {self.out_len}")
        used, effect = _form(data)
        if any(data[used:]):
            raise _refused(data)
        if effect == _WRITE:
            if (self._image is None or data[7:used] != self._image
                    or not self._on_effect or self._write_passed):
                raise _refused(data)
            # Marked before the device is asked, so a failed write is never sent again.
            self._write_passed = True
            self._write_handed = True
        elif effect == _OFF_EFFECT:
            self._on_effect = False                # before writing: if the write fails, stay closed
        packet = bytes([0x00]) + data + bytes(self.out_len - 1 - len(data))
        if self._device.write(packet) < 0:
            raise LinkError("HID write failed")
        if effect == _ON_EFFECT:
            self._on_effect = True                 # only once the open has reached the device

    def read(self, timeout_ms: int) -> bytes:
        """Read one input report of at most `in_len - 1` bytes; b"" when the time-out passes.

        The device is never asked with a time-out below 1 ms: the HID library treats 0 as
        "wait for ever".
        """
        size = self.in_len - 1
        return bytes(self._device.read(size, max(MIN_READ_TIMEOUT_MS, int(timeout_ms))))[:size]

    def close(self) -> None:
        self._device.close()
