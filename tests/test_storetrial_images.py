"""The two contents the store trial may write to file 6D62, and how read content is named."""
import hashlib

import pytest

from leanrgbcontrol.storetrial.images import (
    FACTORY_IMAGE,
    FACTORY_SHA256,
    FILE_EFFECT,
    FILE_LAYERS,
    IMAGE_LENGTH,
    LAYER_LIST,
    classify,
    is_allowed_image,
    static_image,
)

_HEADER_AND_COLOUR = set(range(0, 4)) | set(range(8, 11))


def test_constants():
    assert FILE_LAYERS == 0x6D61
    assert FILE_EFFECT == 0x6D62
    assert IMAGE_LENGTH == 136
    assert LAYER_LIST == bytes([0x69, 0x6C, 0x01, 0x00, 0x08, 0x00, 0x62, 0x6D])
    assert isinstance(FACTORY_IMAGE, bytes)


def test_factory_image_has_the_recorded_hash():
    assert hashlib.sha256(FACTORY_IMAGE).hexdigest() == FACTORY_SHA256
    assert len(FACTORY_IMAGE) == 136


def test_static_image_changes_only_the_header_and_colour():
    image = static_image((0x11, 0x22, 0x33))
    assert isinstance(image, bytes)
    assert len(image) == 136
    assert image[0:4] == bytes([0x7E, 0x20, 0x01, 0x00])
    assert image[8:11] == bytes([0x33, 0x22, 0x11])
    for position in range(136):
        if position not in _HEADER_AND_COLOUR:
            assert image[position] == FACTORY_IMAGE[position], position


@pytest.mark.parametrize("rgb", [(-1, 0, 0), (0, 256, 0), (0, 0, 1.0), (0, 0), (0, 0, 0, 0)])
def test_static_image_refuses_a_value_that_is_not_a_colour(rgb):
    with pytest.raises(ValueError):
        static_image(rgb)


def _changed(data: bytes, position: int, value: int) -> bytes:
    changed = bytearray(data)
    changed[position] = value
    return bytes(changed)


def test_classify():
    assert classify(FACTORY_IMAGE) == ("factory", None)
    assert classify(bytearray(FACTORY_IMAGE)) == ("factory", None)
    assert classify(static_image((255, 0, 0))) == ("static", (255, 0, 0))
    assert classify(static_image((255, 255, 255))) == ("static", (255, 255, 255))
    assert classify(static_image((0x11, 0x22, 0x33))) == ("static", (0x11, 0x22, 0x33))

    unknown = [
        FACTORY_IMAGE[:135],
        FACTORY_IMAGE + b"\x00",
        static_image((1, 2, 3))[:135],
        static_image((1, 2, 3)) + b"\x00",
        b"",
        _changed(FACTORY_IMAGE, 8, 0xFE),
        _changed(static_image((1, 2, 3)), 2, 0x02),
    ]
    static = static_image((1, 2, 3))
    for position in range(136):                 # every byte a static image shares with the factory image
        if position not in _HEADER_AND_COLOUR:
            unknown.append(_changed(static, position, static[position] ^ 0x01))
    assert len(unknown) == 7 + 136 - len(_HEADER_AND_COLOUR)
    for data in unknown:
        assert classify(data) == ("unknown", None)


def test_classify_names_anything_that_is_not_bytes_unknown():
    assert classify(None) == ("unknown", None)
    assert classify(136) == ("unknown", None)
    assert classify(list(FACTORY_IMAGE)) == ("unknown", None)


def test_is_allowed_image():
    assert is_allowed_image(FACTORY_IMAGE)
    assert is_allowed_image(static_image((0, 0, 0)))
    assert not is_allowed_image(_changed(FACTORY_IMAGE, 9, 0x00))
    assert not is_allowed_image(b"")
