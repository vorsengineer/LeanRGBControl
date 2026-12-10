"""The only two contents the store trial may write to the K100 RGB AIR's file 6D62.

Layout of the 136-byte file: effect number (16 bits, low byte first), colour mode, speed,
direction, a zero, number of colours, 4 bytes per colour, number of LEDs, one byte per LED.

- The factory image is the content observed in 6D62 on 2026-12-02 (the "watercolor" effect,
  one colour FF FF FF FF, 124 LEDs).
- A static image is the factory image with bytes 0 to 3 set to 7E 20 01 00 and bytes 8, 9, 10
  set to blue, green, red. Every other byte is the factory image's.
"""
FILE_LAYERS = 0x6D61                 # the profile's list of lighting layers
FILE_EFFECT = 0x6D62                 # the stored lighting effect
IMAGE_LENGTH = 136
LAYER_LIST = bytes.fromhex("696C01000800626D")    # one layer, pointing at 6D62
FACTORY_SHA256 = "5ba2c9dfff42f4bc9bc320a90f2bbfa4f927a2772e53fafdb7ea9b7bedc62afa"

FACTORY_IMAGE = bytes.fromhex(
    "22 00 03 04 00 00 01 FF FF FF FF 7C 04 05 06 07"
    "08 09 0A 0B 0C 0D 0E 0F 10 11 12 13 14 15 16 17"
    "18 19 1A 1B 1C 1D 1E 1F 20 21 22 23 24 25 26 27"
    "28 29 2A 2B 2C 2D 2E 2F 30 31 32 33 34 35 36 37"
    "38 39 65 69 6A 6B 6C 6D 6E 6F 7A 64 77 76 73 75"
    "74 3A 3B 3C 3D 3E 3F 40 41 42 43 44 45 46 47 48"
    "49 4A 4B 4C 4D 4E 4F 50 51 52 53 54 55 56 57 58"
    "59 5A 5B 5C 5D 5E 5F 60 61 62 63 83 84 85 86 7E"
    "7D 7C 80 71 72 66 87 88"
)

_FACTORY_HEADER = FACTORY_IMAGE[0:4]
_FACTORY_COLOUR = FACTORY_IMAGE[8:11]
_STATIC_HEADER = bytes([0x7E, 0x20, 0x01, 0x00])


def _with(data: bytes, header: bytes, colour: bytes) -> bytes:
    return header + data[4:8] + colour + data[11:]


def static_image(rgb: tuple[int, int, int]) -> bytes:
    """The factory image turned into a static colour (r, g, b); the file holds it as b, g, r."""
    if len(rgb) != 3 or any(type(value) is not int or not 0 <= value <= 0xFF for value in rgb):
        raise ValueError("a colour is three ints 0 to 255")
    red, green, blue = rgb
    return _with(FACTORY_IMAGE, _STATIC_HEADER, bytes([blue, green, red]))


def classify(data) -> tuple[str, tuple[int, int, int] | None]:
    """("factory", None), ("static", (r, g, b)) or ("unknown", None) for content read or to write."""
    if not isinstance(data, (bytes, bytearray)):
        return ("unknown", None)
    data = bytes(data)
    if data == FACTORY_IMAGE:
        return ("factory", None)
    if (len(data) == IMAGE_LENGTH and data[0:4] == _STATIC_HEADER
            and _with(data, _FACTORY_HEADER, _FACTORY_COLOUR) == FACTORY_IMAGE):
        return ("static", (data[10], data[9], data[8]))
    return ("unknown", None)


def is_allowed_image(data) -> bool:
    """True for the factory image and for every static image; nothing else may be written."""
    return classify(data)[0] != "unknown"
