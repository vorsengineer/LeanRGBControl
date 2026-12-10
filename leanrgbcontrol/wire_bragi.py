"""Packets and replies for the modern peripheral protocol (K100 RGB AIR, Ironclaw, Slipstream).

Every function returns the bytes after the report ID; the link adds the report ID and padding.
`target` is the device ID: 0 for the device itself (or the receiver), 1 to 7 for a receiver child.
"""

MODE_HARDWARE = 1
MODE_SOFTWARE = 2

PROP_BRIGHTNESS = 0x02
PROP_MODE = 0x03
PROP_PRODUCT_ID = 0x12
PROP_CHILDREN = 0x36

ENDPOINT_PLANAR = 0x01
ENDPOINT_PER_LED = 0x22

WANT_REPLY = 0x08

CMD_SET_PROPERTY = 0x01
CMD_GET_PROPERTY = 0x02
CMD_CLOSE_HANDLE = 0x05
CMD_WRITE_FIRST = 0x06
CMD_WRITE_MORE = 0x07
CMD_OPEN_ENDPOINT = 0x0D
CMD_PING = 0x12
CMD_READ_HANDLE = 0x08
CMD_HANDLE_LENGTH = 0x09

PER_LED_PREFIX = [0x12, 0x00]

FIRST_PACKET_OVERHEAD = 8     # report ID + device ID + command + handle + 4 length bytes
MORE_PACKET_OVERHEAD = 4      # report ID + device ID + command + handle


def _header(target: int, command: int) -> list[int]:
    return [WANT_REPLY + target, command]


def _little_endian(value: int, size: int) -> list[int]:
    return [(value >> (8 * i)) & 0xFF for i in range(size)]


def read_property(target: int, prop: int) -> list[int]:
    """Get property: `prop 00`. The value comes back in reply bytes 3 and 4."""
    return _header(target, CMD_GET_PROPERTY) + [prop, 0x00]


def write_property(target: int, prop: int, value: int) -> list[int]:
    """Set property: `prop 00` then the value as 3 bytes, little-endian."""
    return _header(target, CMD_SET_PROPERTY) + [prop, 0x00] + _little_endian(value, 3)


def open_endpoint(target: int, handle: int, endpoint: int) -> list[int]:
    """Open `endpoint` on `handle`."""
    return _header(target, CMD_OPEN_ENDPOINT) + [handle, endpoint]


def open_resource(target: int, handle: int, resource: int) -> list[int]:
    """Open stored resource `resource` on `handle`: the number as 2 bytes, little-endian."""
    return _header(target, CMD_OPEN_ENDPOINT) + [handle] + _little_endian(resource, 2)


def handle_length(target: int, handle: int) -> list[int]:
    """Ask how many bytes the resource open on `handle` holds."""
    return _header(target, CMD_HANDLE_LENGTH) + [handle]


def read_handle(target: int, handle: int) -> list[int]:
    """Read the next chunk from the resource open on `handle`."""
    return _header(target, CMD_READ_HANDLE) + [handle]


def close_handle(target: int, handle: int) -> list[int]:
    """Close handle: `01 handle`."""
    return _header(target, CMD_CLOSE_HANDLE) + [0x01, handle]


def ping(target: int) -> list[int]:
    """Ping, no arguments."""
    return _header(target, CMD_PING)


def lighting_packets(target: int, handle: int, data: list[int], out_len: int) -> list[list[int]]:
    """Split a colour buffer into one write packet and as many continuation packets as needed.

    The first packet carries the total buffer length (4 bytes, little-endian) and the first
    `out_len - 8` bytes; each continuation carries the next `out_len - 4` bytes.
    """
    first_size = out_len - FIRST_PACKET_OVERHEAD
    more_size = out_len - MORE_PACKET_OVERHEAD
    packets = [_header(target, CMD_WRITE_FIRST) + [handle] + _little_endian(len(data), 4) + data[:first_size]]
    for start in range(first_size, len(data), more_size):
        packets.append(_header(target, CMD_WRITE_MORE) + [handle] + data[start:start + more_size])
    return packets


def per_led_frame(rgb: tuple[int, int, int], leds: int) -> list[int]:
    """Colour buffer for endpoint 22: `12 00`, then R G B for each LED slot."""
    return PER_LED_PREFIX + list(rgb) * leds


def planar_frame(rgb: tuple[int, int, int], leds: int) -> list[int]:
    """Colour buffer for endpoint 01: all reds, then all greens, then all blues."""
    r, g, b = rgb
    return [r] * leds + [g] * leds + [b] * leds


def reply_status(reply) -> int:
    """Status byte of a reply (0 = success); -1 when the reply is missing or shorter than 3 bytes."""
    if not reply or len(reply) < 3:
        return -1
    return reply[2]


def reply_value(reply) -> int | None:
    """16-bit little-endian value from reply bytes 3 and 4; None unless the status is 0 and both are present."""
    if reply_status(reply) != 0 or len(reply) < 5:
        return None
    return reply[3] | (reply[4] << 8)


def reply_length(reply) -> int | None:
    """32-bit little-endian length from reply bytes 5 to 8; None unless the status is 0 and all are present."""
    if reply_status(reply) != 0 or len(reply) < 9:
        return None
    return reply[5] | (reply[6] << 8) | (reply[7] << 16) | (reply[8] << 24)


def children_from_mask(mask: int | None) -> list[int]:
    """Connected receiver children: bit n set means child n (1 to 7). Other bits are ignored."""
    if not mask:
        return []
    return [n for n in range(1, 8) if mask & (1 << n)]
