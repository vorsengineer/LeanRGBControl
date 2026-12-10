"""The one place that writes to and reads from an open HID interface.

At DEBUG level every packet sent and every reply read is logged, cut to its first 16 bytes.

A fixed rule keeps the app's normal code off the stored files of modern peripherals, even by a
bug: for a packet whose first byte is a device ID 08 to 0F, writing to a handle other than 0,
reading a handle, asking a handle's length, and opening anything other than endpoint 22 or 01
on handle 0 are refused before a byte is written. Closes, property reads and sets, and pings
pass. Hub and mousepad packets never start with 08 to 0F. The keyboard's store session does
not go through this link.
"""
import logging

log = logging.getLogger(__name__)

DEFAULT_OUT_LEN = 65
DEFAULT_IN_LEN = 17
LOGGED_BYTES = 16

_DEVICE_IDS = range(0x08, 0x10)
_WRITE_COMMANDS = (0x06, 0x07)
_HANDLE_COMMANDS = (0x08, 0x09)          # read a handle, ask its length
_OPEN = 0x0D
_ALLOWED_OPENS = ((0x00, 0x22), (0x00, 0x01))   # handle 0 on the per-LED or the planar endpoint


class LinkError(RuntimeError):
    """A packet could not be sent on a HID link."""


def _hex(data: bytes) -> str:
    return " ".join(f"{byte:02x}" for byte in data[:LOGGED_BYTES])


def _refused(payload: bytes) -> bool:
    """True for a packet that could open, read or write a stored file (see the module text)."""
    if len(payload) < 2 or payload[0] not in _DEVICE_IDS:
        return False
    command = payload[1]
    if command in _WRITE_COMMANDS:
        return len(payload) < 3 or payload[2] != 0x00
    if command in _HANDLE_COMMANDS:
        return True
    if command == _OPEN:
        return tuple(payload.rstrip(b"\0")[2:]) not in _ALLOWED_OPENS
    return False


class HidLink:
    """An open HID interface with known report lengths.

    `out_len` and `in_len` include the report-id byte.
    """

    def __init__(self, device, *, in_len: int, out_len: int, strict_writes: bool):
        self._device = device
        self.in_len = in_len
        self.out_len = out_len
        self._strict_writes = strict_writes

    def send(self, payload) -> None:
        """Write one output report: report id 00, the payload, zero padding to `out_len`.

        A packet the fixed rule refuses raises LinkError and nothing is written.
        """
        packet = bytes([0x00]) + bytes(payload)
        if len(packet) > self.out_len:
            raise LinkError(f"packet of {len(packet)} bytes exceeds report length {self.out_len}")
        if _refused(packet[1:]):
            raise LinkError("packet refused: normal code may not open, read or write a stored file")
        if log.isEnabledFor(logging.DEBUG):
            log.debug("> %s", _hex(packet[1:]))
        packet += bytes(self.out_len - len(packet))
        written = self._device.write(packet)
        if self._strict_writes and written < 0:
            raise LinkError(f"HID write failed: {self._device.error()}")

    def read(self, size: int, timeout_ms: int) -> bytes:
        """Read one input report; empty when the timeout passes without one."""
        reply = bytes(self._device.read(size, timeout_ms))
        if log.isEnabledFor(logging.DEBUG):
            log.debug("< %s", _hex(reply) if reply else "(no reply)")
        return reply

    def close(self) -> None:
        self._device.close()


def open_link(path: bytes, *, strict_writes: bool) -> HidLink:
    """Open the HID interface at `path`.

    With `strict_writes` a failed write raises LinkError; otherwise it is ignored.
    A report length that reads as 0 falls back to 65 out / 17 in.
    """
    from leanrgbcontrol import hidutil

    in_len, out_len = hidutil.report_lengths(path)
    device = hidutil.open_path(path)
    return HidLink(
        device,
        in_len=in_len or DEFAULT_IN_LEN,
        out_len=out_len or DEFAULT_OUT_LEN,
        strict_writes=strict_writes,
    )
