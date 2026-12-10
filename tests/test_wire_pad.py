from leanrgbcontrol import wire_pad as wp


def test_pad_packets():
    assert wp.takeover() == [[7, 5, 2, 0, 1], [7, 4, 2, 0, 0]]
    assert wp.hand_back() == [[7, 5, 1, 0, 1], [7, 4, 1, 0, 0]]
    assert wp.zone_colours((1, 2, 3)) == [7, 0x22, 0x14, 0] + [1, 2, 3] * 15


def test_mode_select_commands_in_sending_order():
    assert (wp.CMD_MODE_SELECT_FIRST, wp.CMD_MODE_SELECT_SECOND) == (0x05, 0x04)
