"""Packets for the lighting hub protocol (Lighting Node PRO, LT100).

Every function returns the bytes after the report ID; the link adds the report ID and padding.
Replies from the hub are not parsed.
"""

MAX_LEDS = 204
CHUNK_LEDS = 50

CMD_COLOUR_PLANE = 0x32
CMD_COMMIT = 0x33
CMD_LEAD_IN = 0x34
CMD_CHANNEL_MODE = 0x38
CMD_STORED_GROUP = 0x35
CMD_CLEAR_STORED = 0x37
CMD_STORED_BRIGHTNESS = 0x39

MODE_HARDWARE = 0x01
MODE_SOFTWARE = 0x02

EFFECT_RAINBOW = 0x00
EFFECT_STATIC = 0x04

STORED_GROUP_LEN = 24

PLANES = (0, 1, 2)            # red, green, blue


def channel_mode(channel: int, software: bool) -> list[int]:
    """`38 ch mode`: software (host-driven) or hardware (onboard effect)."""
    return [CMD_CHANNEL_MODE, channel, MODE_SOFTWARE if software else MODE_HARDWARE]


def lead_in(channel: int) -> list[int]:
    """`34 ch`: must come before the colour packets of the channel."""
    return [CMD_LEAD_IN, channel]


def colour_plane(channel: int, start: int, count: int, plane: int, value: int) -> list[int]:
    """`32 ch start count plane`, then `value` once per LED (plane 0 red, 1 green, 2 blue)."""
    return [CMD_COLOUR_PLANE, channel, start, count, plane] + [value] * count


def commit() -> list[int]:
    """`33 FF`: show what was sent."""
    return [CMD_COMMIT, 0xFF]


def channel_packets(channel: int, leds: int, rgb: tuple[int, int, int]) -> list[list[int]]:
    """All packets that set one channel to a static colour, without the commit.

    Software mode, lead-in, then for each chunk of at most 50 LEDs the red, green and blue planes.
    `leds` is clamped to 0..MAX_LEDS; a channel with no LEDs gets no packets.
    """
    leds = max(0, min(leds, MAX_LEDS))
    if leds == 0:
        return []
    packets = [channel_mode(channel, software=True), lead_in(channel)]
    for start in range(0, leds, CHUNK_LEDS):
        count = min(CHUNK_LEDS, leds - start)
        for plane in PLANES:
            packets.append(colour_plane(channel, start, count, plane, rgb[plane]))
    return packets


def clear_stored(channel: int) -> list[int]:
    """`37 ch`: forget the effects stored for the channel."""
    return [CMD_CLEAR_STORED, channel]


def stored_group(channel: int, leds: int, effect: int, rgb=(0, 0, 0)) -> list[int]:
    """`35 ch 00 leds effect 01 01 00 00 R G B`, zero-padded to 24 bytes: one stored effect over LEDs 0..leds-1."""
    r, g, b = rgb
    packet = [CMD_STORED_GROUP, channel, 0, leds, effect, 1, 1, 0, 0, r, g, b]
    return packet + [0] * (STORED_GROUP_LEN - len(packet))


def stored_brightness(channel: int, percent: int) -> list[int]:
    """`39 ch percent`: brightness of the stored effect."""
    return [CMD_STORED_BRIGHTNESS, channel, percent]


def store_packets(channel: int, leds: int, effect: int, rgb=(0, 0, 0)) -> list[list[int]]:
    """All packets that store one effect for one channel in the hub's memory, without the commit.

    Clear, lead-in, hardware mode, the effect, full brightness.
    `leds` is clamped to 0..MAX_LEDS; a channel with no LEDs gets no packets.
    """
    leds = max(0, min(leds, MAX_LEDS))
    if leds == 0:
        return []
    return [clear_stored(channel), lead_in(channel), channel_mode(channel, software=False),
            stored_group(channel, leds, effect, rgb), stored_brightness(channel, 100)]
