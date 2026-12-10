"""The K100 RGB AIR's stored effect: classes of content, the two images, hashes."""
import pytest

from leanrgbcontrol.k100_effect import (
    EFFECT_LENGTH, FACTORY, FIRMWARE, KNOWN_LIST_SHA256, OTHER, STATIC, UNRECOGNISED,
    classify, firmware_text, image_for, note_value, sha256_hex,
)
from leanrgbcontrol.storetrial import images as trial    # reference bytes only


def _changed(data: bytes, index: int, value: int | None = None) -> bytes:
    out = bytearray(data)
    out[index] = data[index] ^ 0x01 if value is None else value
    return bytes(out)


def test_known_list_hash_is_the_trial_factory_list():
    assert sha256_hex(trial.FACTORY_IMAGE[11:]) == KNOWN_LIST_SHA256
    assert len(trial.FACTORY_IMAGE) == EFFECT_LENGTH


_STATIC_112233 = trial.static_image((0x11, 0x22, 0x33))

_CLASSIFY_CASES = (
    [("factory", trial.FACTORY_IMAGE, (FACTORY, None)),
     ("factory bytearray", bytearray(trial.FACTORY_IMAGE), (FACTORY, None)),
     ("static", _STATIC_112233, (STATIC, (0x11, 0x22, 0x33)))]
    # factory with one of bytes 0..10 changed: 22 00 03 04 00 00 01 FF is not the static prefix
    + [(f"factory byte {i}", _changed(trial.FACTORY_IMAGE, i), (OTHER, None)) for i in range(11)]
    + [(f"static byte {i}", _changed(_STATIC_112233, i), (OTHER, None)) for i in range(8)]
    + [("135 bytes", trial.FACTORY_IMAGE[:135], (UNRECOGNISED, None)),
       ("137 bytes", trial.FACTORY_IMAGE + b"\x00", (UNRECOGNISED, None)),
       ("empty", b"", (UNRECOGNISED, None)),
       ("list", list(trial.FACTORY_IMAGE), (UNRECOGNISED, None)),
       ("none", None, (UNRECOGNISED, None))]
    + [(f"factory led byte {i}", _changed(trial.FACTORY_IMAGE, i), (UNRECOGNISED, None))
       for i in range(11, 136)]
    + [(f"static led byte {i}", _changed(_STATIC_112233, i), (UNRECOGNISED, None))
       for i in range(11, 136)]
)


@pytest.mark.parametrize("data, expected", [case[1:] for case in _CLASSIFY_CASES],
                         ids=[case[0] for case in _CLASSIFY_CASES])
def test_classify_factory_static_other_unrecognised(data, expected):
    assert classify(data) == expected


_OTHER_CONTENT = _changed(trial.FACTORY_IMAGE, 2, 0x05)


@pytest.mark.parametrize("rgb", [(0, 0, 0), (255, 255, 0), (0, 0x4D, 0xFF), (0x11, 0x22, 0x33)])
def test_image_for_matches_the_trial(rgb):
    other_colour = (0x99, 0x88, 0x77)
    assert classify(_OTHER_CONTENT)[0] == OTHER
    for current in (trial.FACTORY_IMAGE, trial.static_image(other_colour), _OTHER_CONTENT,
                    bytearray(trial.FACTORY_IMAGE)):
        image = image_for(current, rgb)
        assert type(image) is bytes
        assert image == trial.static_image(rgb)
        assert image_for(current, None) == trial.FACTORY_IMAGE
    assert classify(image_for(trial.FACTORY_IMAGE, rgb)) == (STATIC, rgb)


_UNRECOGNISED_CONTENTS = [trial.FACTORY_IMAGE[:135], _changed(trial.FACTORY_IMAGE, 50), b"",
                          list(trial.FACTORY_IMAGE)]
_BAD_COLOURS = [(256, 0, 0), (0, 0), (1.0, 0, 0), (-1, 0, 0), (0, 0, 0, 0), (True, 0, 0), "abc",
                7]


@pytest.mark.parametrize(
    "current, rgb",
    [(content, rgb) for content in _UNRECOGNISED_CONTENTS for rgb in [(1, 2, 3), None]]
    + [(trial.FACTORY_IMAGE, rgb) for rgb in _BAD_COLOURS])
def test_image_for_refuses(current, rgb):
    with pytest.raises(ValueError):
        image_for(current, rgb)


def test_note_value():
    assert note_value(trial.FACTORY_IMAGE) == "factory"
    assert note_value(trial.static_image((0, 0x4D, 0xFF))) == "004DFF"
    assert note_value(trial.static_image((0xAB, 0xCD, 0xEF))) == "ABCDEF"
    assert note_value(_OTHER_CONTENT) == "other"
    assert note_value(trial.FACTORY_IMAGE[:135]) == "unrecognised"


def test_firmware_text():
    assert firmware_text(FIRMWARE) == "5.13.81"
    assert firmware_text(bytes.fromhex("050E0201")) == "5.14.258"


def test_sha256_hex_is_lower_case():
    assert sha256_hex(b"") == "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855"


_EMPTY_SHA256 = "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855"


def test_sha256_hex_takes_only_bytes():
    assert sha256_hex(bytearray(b"")) == _EMPTY_SHA256
    assert sha256_hex(memoryview(b"")) == _EMPTY_SHA256
    for value in (5, "ab", None, [1, 2]):
        with pytest.raises(TypeError):
            sha256_hex(value)


class _ChangesWhenRead(bytearray):
    """Content that changes one LED byte each time it is indexed or sliced."""

    def __getitem__(self, index):
        super().__setitem__(50, super().__getitem__(50) ^ 0x01)
        return super().__getitem__(index)


@pytest.mark.parametrize("rgb", [None, (0x11, 0x22, 0x33)])
def test_image_for_reads_its_input_once(rgb):
    current = _ChangesWhenRead(trial.FACTORY_IMAGE)
    image = image_for(current, rgb)
    assert image == image_for(trial.FACTORY_IMAGE, rgb)
    assert classify(image)[0] in (FACTORY, STATIC)


def test_firmware_text_takes_only_4_bytes():
    for value in (b"\x05\x0d\x51", b"\x05\x0d\x51\x00\x00"):
        with pytest.raises(ValueError):
            firmware_text(value)


def test_static_image_colour_order_literally():
    image = image_for(trial.FACTORY_IMAGE, (0x11, 0x22, 0x33))
    assert image[0:8] == bytes.fromhex("7E200100000001FF")
    assert image[8:11] == bytes([0x33, 0x22, 0x11])
