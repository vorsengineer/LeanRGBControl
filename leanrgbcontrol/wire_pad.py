"""Packets for the MM800 mousepad protocol.

Every function returns the bytes after the report ID; the link adds the report ID and padding.
The pad never replies.
"""

ZONES = 15

PREFIX = 0x07
CMD_ZONE_COLOURS = 0x22
CMD_MODE_SELECT_FIRST = 0x05     # sent first, ends `00 01`
CMD_MODE_SELECT_SECOND = 0x04    # sent second, ends `00 00`

SOFTWARE = 0x02
HARDWARE = 0x01

ZONE_COLOURS_MARKER = 0x14    # sent as is; not the zone count


def _mode_select_packets(mode: int) -> list[list[int]]:
    """The two mode selects, both carrying the same hardware/software value."""
    return [
        [PREFIX, CMD_MODE_SELECT_FIRST, mode, 0x00, 0x01],
        [PREFIX, CMD_MODE_SELECT_SECOND, mode, 0x00, 0x00],
    ]


def takeover() -> list[list[int]]:
    """First mode select to software, then second mode select to software."""
    return _mode_select_packets(SOFTWARE)


def zone_colours(rgb: tuple[int, int, int]) -> list[int]:
    """`07 22 14 00`, then R G B for each of the 15 zones."""
    return [PREFIX, CMD_ZONE_COLOURS, ZONE_COLOURS_MARKER, 0x00] + list(rgb) * ZONES


def hand_back() -> list[list[int]]:
    """First mode select to hardware, then second mode select to hardware."""
    return _mode_select_packets(HARDWARE)
