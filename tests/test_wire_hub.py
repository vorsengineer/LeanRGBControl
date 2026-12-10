from leanrgbcontrol import wire_hub as wh


def test_single_packets():
    assert wh.channel_mode(0, software=True) == [0x38, 0, 2]
    assert wh.channel_mode(1, software=False) == [0x38, 1, 1]
    assert wh.lead_in(1) == [0x34, 1]
    assert wh.colour_plane(0, 50, 20, 1, 32) == [0x32, 0, 50, 20, 1] + [32] * 20
    assert wh.commit() == [0x33, 0xFF]


def test_channel_packets_order():
    p = wh.channel_packets(0, 120, (255, 32, 0))
    assert len(p) == 11
    assert p[0] == [0x38, 0, 2] and p[1] == [0x34, 0]
    assert [x[:5] for x in p[2:5]] == [[0x32, 0, 0, 50, 0], [0x32, 0, 0, 50, 1], [0x32, 0, 0, 50, 2]]
    assert p[5][:5] == [0x32, 0, 50, 50, 0]
    assert p[-1] == [0x32, 0, 100, 20, 2] + [0] * 20


def test_channel_packets_small_and_empty():
    assert len(wh.channel_packets(1, 50, (1, 2, 3))) == 5
    assert wh.channel_packets(0, 0, (1, 2, 3)) == []


def test_channel_packets_clamp_to_max_leds():
    p = wh.channel_packets(0, 500, (1, 2, 3))
    assert p[-1] == [0x32, 0, 200, 4, 2] + [3] * 4
    assert p == wh.channel_packets(0, wh.MAX_LEDS, (1, 2, 3))


def test_stored_packets_bytes():
    assert wh.clear_stored(1) == [0x37, 1]
    assert wh.stored_brightness(0, 100) == [0x39, 0, 0x64]
    assert wh.stored_group(0, 120, wh.EFFECT_STATIC, (0, 255, 0)) == [0x35, 0, 0, 0x78, 0x04, 1, 1, 0, 0, 0, 0xFF, 0] + [0] * 12
    assert wh.stored_group(1, 108, wh.EFFECT_RAINBOW) == [0x35, 1, 0, 0x6C, 0x00, 1, 1, 0, 0] + [0] * 15
    assert len(wh.stored_group(0, 1, wh.EFFECT_STATIC, (1, 2, 3))) == 24


def test_store_packets_sequence():
    p = wh.store_packets(0, 120, wh.EFFECT_STATIC, (0, 255, 0))
    assert p == [[0x37, 0], [0x34, 0], [0x38, 0, 1],
                 [0x35, 0, 0, 0x78, 0x04, 1, 1, 0, 0, 0, 0xFF, 0] + [0] * 12, [0x39, 0, 0x64]]


def test_store_packets_empty_and_clamped():
    assert wh.store_packets(0, 0, wh.EFFECT_STATIC, (1, 2, 3)) == []
    assert wh.store_packets(0, 250, wh.EFFECT_STATIC, (1, 2, 3))[3][3] == 204
