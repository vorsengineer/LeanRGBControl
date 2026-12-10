"""The K100 RGB AIR's stored lighting effect (file 6D62): classes of content and the images.

Layout of the 136-byte file: effect number (16 bits, low byte first), colour mode, speed,
direction, a zero, number of colours, 4 bytes per colour, number of LEDs, one byte per LED.
Bytes 11 to 135 (the LED count 7C and the 124 LED numbers) are the "known list" when their
SHA-256 is KNOWN_LIST_SHA256: the list proven on a K100 RGB AIR with firmware 5.13.81.

Only two images may ever be written, both built from content just read whose LED list is the
known list:
- the factory effect: FACTORY_HEADER + bytes 11 to 135;
- a static colour: STATIC_PREFIX + blue, green, red + bytes 11 to 135.
Pure: nothing here talks to a device.
"""
import hashlib

FILE_LAYERS = 0x6D61                 # the profile's list of lighting layers
FILE_EFFECT = 0x6D62                 # the stored lighting effect
EFFECT_LENGTH = 136
LAYER_LIST = bytes.fromhex("696C01000800626D")             # one layer, pointing at 6D62
LENGTH_REPLY = bytes.fromhex("080D88000000")               # length reply bytes 3..8 for 6D62
FIRMWARE = bytes.fromhex("050D5100")                       # get property 13 reply bytes 3..6
FACTORY_HEADER = bytes.fromhex("22000304000001FFFFFFFF")   # 11 bytes
STATIC_PREFIX = bytes.fromhex("7E200100000001FF")          # 8 bytes, then B G R
KNOWN_LIST_SHA256 = "5f110e210d64fab5e91bcbc4e53dc495e1c24d2103df329a091c36d153e11550"

FACTORY, STATIC, OTHER, UNRECOGNISED = "factory", "static", "other", "unrecognised"


def sha256_hex(data: bytes) -> str:
    """SHA-256 of the bytes, as lower-case hex; TypeError for anything but bytes, bytearray or memoryview."""
    if not isinstance(data, (bytes, bytearray, memoryview)):
        raise TypeError("SHA-256 is taken of bytes only")
    return hashlib.sha256(bytes(data)).hexdigest()


def classify(data) -> tuple[str, tuple[int, int, int] | None]:
    """(FACTORY, None), (STATIC, (r, g, b)), (OTHER, None) or (UNRECOGNISED, None).

    Anything that is not 136 bytes with the known LED list is UNRECOGNISED.
    """
    if not isinstance(data, (bytes, bytearray)) or len(data) != EFFECT_LENGTH:
        return (UNRECOGNISED, None)
    data = bytes(data)
    if sha256_hex(data[11:EFFECT_LENGTH]) != KNOWN_LIST_SHA256:
        return (UNRECOGNISED, None)
    if data[0:11] == FACTORY_HEADER:
        return (FACTORY, None)
    if data[0:8] == STATIC_PREFIX:
        return (STATIC, (data[10], data[9], data[8]))
    return (OTHER, None)


def _check_colour(rgb) -> tuple[int, int, int]:
    try:
        values = tuple(rgb)
    except TypeError:
        raise ValueError("a colour is three ints 0 to 255") from None
    if (len(values) != 3
            or any(type(value) is not int or not 0 <= value <= 0xFF for value in values)):
        raise ValueError("a colour is three ints 0 to 255")
    return values


def image_for(current: bytes, rgb: tuple[int, int, int] | None) -> bytes:
    """The image to write: the factory effect (rgb None) or the static colour rgb.

    Built from `current`, the content just read; raises ValueError when that content is
    UNRECOGNISED or rgb is not three ints 0 to 255.
    """
    if not isinstance(current, (bytes, bytearray)):
        raise ValueError("the stored effect is not one this app can replace")
    current = bytes(current)      # one copy: what is classified is what the LED list is taken from
    if classify(current)[0] == UNRECOGNISED:
        raise ValueError("the stored effect is not one this app can replace")
    led_list = current[11:EFFECT_LENGTH]
    if rgb is None:
        image = FACTORY_HEADER + led_list
    else:
        red, green, blue = _check_colour(rgb)
        image = STATIC_PREFIX + bytes([blue, green, red]) + led_list
    if classify(image)[0] not in (FACTORY, STATIC):
        raise ValueError("the image built is not one of the two proven images")
    return image


def note_value(data) -> str:
    """"factory", "RRGGBB" (upper case), "other" or "unrecognised" for the content."""
    kind, rgb = classify(data)
    if kind == STATIC:
        return "%02X%02X%02X" % rgb
    return kind


def firmware_text(value: bytes) -> str:
    """The 4 firmware bytes (reply bytes 3..6) as "major.minor.build"; build is little-endian."""
    if len(value) != 4:
        raise ValueError("firmware is 4 bytes")
    return f"{value[0]}.{value[1]}.{int.from_bytes(value[2:4], 'little')}"
