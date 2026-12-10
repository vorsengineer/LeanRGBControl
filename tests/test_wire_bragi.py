from leanrgbcontrol import wire_bragi as wb


def test_property_packets():
    assert wb.read_property(0, 0x03) == [0x08, 0x02, 0x03, 0x00]
    assert wb.read_property(3, 0x12) == [0x0B, 0x02, 0x12, 0x00]
    assert wb.write_property(0, 0x03, 2) == [0x08, 0x01, 0x03, 0x00, 0x02, 0x00, 0x00]
    assert wb.write_property(0, 0x02, 999) == [0x08, 0x01, 0x02, 0x00, 0xE7, 0x03, 0x00]


def test_handle_and_ping_packets():
    assert wb.open_endpoint(0, 0, 0x22) == [0x08, 0x0D, 0x00, 0x22]
    assert wb.close_handle(0, 1) == [0x08, 0x05, 0x01, 0x01]
    assert wb.ping(2) == [0x0A, 0x12]


def test_frames():
    assert wb.per_led_frame((1, 2, 3), 2) == [0x12, 0x00, 1, 2, 3, 1, 2, 3]
    assert wb.planar_frame((1, 2, 3), 2) == [1, 1, 2, 2, 3, 3]


def test_lighting_fits_one_large_report():
    data = wb.per_led_frame((1, 2, 3), 137)          # 413 bytes
    packets = wb.lighting_packets(0, 0, data, 1025)
    assert packets == [[0x08, 0x06, 0x00, 0x9D, 0x01, 0x00, 0x00] + data]


def test_lighting_is_split_on_a_small_report():
    data = wb.per_led_frame((1, 2, 3), 137)
    packets = wb.lighting_packets(1, 0, data, 65)
    assert len(packets) == 7
    assert packets[0] == [0x09, 0x06, 0x00, 0x9D, 0x01, 0x00, 0x00] + data[:57]
    assert packets[1] == [0x09, 0x07, 0x00] + data[57:118]
    assert packets[-1] == [0x09, 0x07, 0x00] + data[362:]
    assert all(len(p) <= 64 for p in packets)


def test_lighting_exact_fit_has_no_empty_continuation():
    assert len(wb.lighting_packets(0, 0, [7] * 57, 65)) == 1


def test_replies():
    assert wb.reply_status([0, 2, 0, 0xAB, 0x1B]) == 0
    assert wb.reply_value([0, 2, 0, 0xAB, 0x1B]) == 0x1BAB
    assert wb.reply_status([0, 2, 5, 0, 0]) == 5 and wb.reply_value([0, 2, 5, 0, 0]) is None
    assert wb.reply_status([]) == -1 and wb.reply_status(None) == -1 and wb.reply_status([0, 2]) == -1
    assert wb.reply_value([0, 2, 0]) is None        # status ok but no value bytes


def test_reply_value_needs_both_value_bytes():
    assert wb.reply_value([0, 2, 0, 0xAB]) is None
    assert wb.reply_value(None) is None


def test_children_from_mask():
    assert wb.children_from_mask(0b00100110) == [1, 2, 5]
    assert wb.children_from_mask(0) == [] and wb.children_from_mask(None) == []
    assert wb.children_from_mask(0b1) == []          # bit 0 is the receiver itself


def test_children_from_mask_ignores_bits_above_seven():
    assert wb.children_from_mask(0x1F80) == [7]


def test_open_resource_has_a_16_bit_number():
    assert wb.open_resource(0, 1, 0x22) == [0x08, 0x0D, 0x01, 0x22, 0x00]
    assert wb.open_resource(0, 1, 0x6D65) == [0x08, 0x0D, 0x01, 0x65, 0x6D]


def test_open_resource_matches_open_endpoint_up_to_ff():
    for handle in (0, 1, 2):
        for resource in range(0x100):
            assert wb.open_resource(0, handle, resource) == wb.open_endpoint(0, handle, resource) + [0x00]


def test_length_and_read_packets():
    assert wb.handle_length(0, 1) == [0x08, 0x09, 0x01]
    assert wb.read_handle(0, 1) == [0x08, 0x08, 0x01]
    assert wb.CMD_HANDLE_LENGTH == 0x09 and wb.CMD_READ_HANDLE == 0x08


def test_reply_length():
    assert wb.reply_length(bytes([0x00, 0x09, 0x00, 0xAA, 0xBB, 0x9D, 0x01, 0x00, 0x00])) == 413
    assert wb.reply_length([0x00, 0x09, 0x00, 0xAA, 0xBB, 0x9D, 0x01, 0x00, 0x00, 0x00]) == 413
    assert wb.reply_length([0x00, 0x09, 0x00, 0, 0, 0x04, 0x03, 0x02, 0x01]) == 0x01020304
    assert wb.reply_length([0x00, 0x09, 0x01, 0, 0, 0x9D, 0x01, 0x00, 0x00]) is None   # status 1
    assert wb.reply_length([0x00, 0x09, 0x00, 0, 0, 0x9D, 0x01, 0x00]) is None         # 8 bytes
    assert wb.reply_length(b"") is None
    assert wb.reply_length(None) is None
