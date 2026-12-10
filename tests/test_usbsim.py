import pytest

from leanrgbcontrol import hidutil
from tests.golden.usbsim import UsbSim

VID = hidutil.CORSAIR_VID


def test_real_hid_access_is_blocked():
    with pytest.raises(AssertionError):
        hidutil.find(hidutil.CORSAIR_VID, 0x1BAB)
    with pytest.raises(AssertionError):
        hidutil.open_path(b"x")
    with pytest.raises(AssertionError):
        hidutil.report_lengths(b"x")
    with pytest.raises(AssertionError):
        hidutil.hid.device()
    if hasattr(hidutil.hid, "Device"):
        with pytest.raises(AssertionError):
            hidutil.hid.Device()


def test_install_still_works_with_hid_device_blocked(monkeypatch):
    _sim(monkeypatch, {"name": "pad", "kind": "mm800"})
    dev = hidutil.open_path(hidutil.find(VID, 0x1B3B, interface=0)[0]["path"])
    assert dev.read(65, 50) == []
    with pytest.raises(AssertionError):
        hidutil.hid.device()


def _sim(monkeypatch, *world):
    sim = UsbSim(list(world))
    sim.install(monkeypatch)
    return sim


def _request(dev, payload, length):
    pkt = bytes([0x00] + payload)
    return dev.write(pkt + bytes(length - len(pkt)))


def test_enumeration_has_matching_and_non_matching_interfaces(monkeypatch):
    _sim(monkeypatch, {"name": "kb", "kind": "k100air"}, {"name": "lnp", "kind": "lnp"})
    kb = hidutil.hid.enumerate(VID, 0x1BAB)
    assert sorted((d["interface_number"], d["usage_page"], d["usage"]) for d in kb) == [(1, 0xFF42, 1), (2, 0xFF42, 2)]
    assert all(b"kb" in d["path"] for d in kb)
    assert len({d["path"] for d in kb}) == 2
    assert len(hidutil.find(VID, 0x1BAB, interface=1, usage_page=0xFF42, usage=1)) == 1
    hub = hidutil.hid.enumerate(VID, 0x0C0B)
    assert sorted(d["usage_page"] for d in hub) == [0x0001, 0xFFC0]
    assert len(hidutil.find(VID, 0x0C0B, usage_page=0xFFC0)) == 1
    assert len(hidutil.hid.enumerate(VID, 0)) == 4
    assert hidutil.hid.enumerate(VID, 0x1B3B) == []


def test_report_lengths_and_override(monkeypatch):
    _sim(monkeypatch, {"name": "kb", "kind": "k100air"}, {"name": "pad", "kind": "mm800", "report_lengths": (0, 0)})
    assert hidutil.report_lengths(hidutil.find(VID, 0x1BAB, interface=1)[0]["path"]) == (1025, 1025)
    assert hidutil.report_lengths(hidutil.find(VID, 0x1B3B, interface=0)[0]["path"]) == (0, 0)


def test_k100air_get_mode_replies_status_0_value_1(monkeypatch):
    _sim(monkeypatch, {"name": "kb", "kind": "k100air"})
    dev = hidutil.open_path(hidutil.find(VID, 0x1BAB, interface=1)[0]["path"])
    assert _request(dev, [0x08, 0x02, 0x03, 0x00], 1025) == 1025
    reply = dev.read(1024, 500)
    assert len(reply) == 1024
    assert reply[:5] == [0x00, 0x02, 0x00, 0x01, 0x00]


def test_ironclaw_open_per_led_endpoint_replies_status_3(monkeypatch):
    _sim(monkeypatch, {"name": "mouse", "kind": "ironclaw"})
    dev = hidutil.open_path(hidutil.find(VID, 0x1B4C, interface=1)[0]["path"])
    _request(dev, [0x08, 0x0D, 0x00, 0x22], 65)
    assert dev.read(64, 500)[:3] == [0x00, 0x0D, 3]
    _request(dev, [0x08, 0x0D, 0x00, 0x01], 65)
    assert dev.read(64, 500)[:3] == [0x00, 0x0D, 0]


def test_receiver_children_bitmask_and_child_pid(monkeypatch):
    _sim(monkeypatch, {"name": "rx", "kind": "receiver",
                       "children": {1: {"pid": 0x1BAB, "per_led_endpoint": True}, 4: {"pid": None}}})
    dev = hidutil.open_path(hidutil.find(VID, 0x1BA6, interface=1)[0]["path"])
    _request(dev, [0x08, 0x02, 0x36, 0x00], 65)
    assert dev.read(64, 500)[:5] == [0x00, 0x02, 0, 0b10010, 0]
    _request(dev, [0x09, 0x02, 0x12, 0x00], 65)
    assert dev.read(64, 500)[:5] == [0x01, 0x02, 0, 0xAB, 0x1B]
    _request(dev, [0x0C, 0x02, 0x12, 0x00], 65)
    assert dev.read(64, 500)[2] != 0


def test_reject_write_at_counts_packets_of_each_lighting_write(monkeypatch):
    _sim(monkeypatch, {"name": "mouse", "kind": "ironclaw", "reject_write_at": 2})
    dev = hidutil.open_path(hidutil.find(VID, 0x1B4C, interface=1)[0]["path"])
    statuses = []
    for cmd in (0x06, 0x07, 0x07, 0x06, 0x07):
        _request(dev, [0x08, cmd, 0x00], 65)
        statuses.append(dev.read(64, 500)[2])
    assert statuses == [0, 9, 0, 0, 9]


def test_hub_write_is_followed_by_16_byte_reply(monkeypatch):
    _sim(monkeypatch, {"name": "lnp", "kind": "lnp"})
    dev = hidutil.open_path(hidutil.find(VID, 0x0C0B, usage_page=0xFFC0)[0]["path"])
    _request(dev, [0x33, 0xFF], 65)
    assert dev.read(17, 100) == [0] * 16
    assert dev.read(17, 100) == []


def test_pad_never_replies(monkeypatch):
    _sim(monkeypatch, {"name": "pad", "kind": "mm800"})
    dev = hidutil.open_path(hidutil.find(VID, 0x1B3B, interface=0)[0]["path"])
    _request(dev, [0x07, 0x05, 0x02, 0x00, 0x01], 65)
    assert dev.read(65, 50) == []


def test_poke_revert_changes_mode_read(monkeypatch):
    sim = _sim(monkeypatch, {"name": "kb", "kind": "k100air"})
    dev = hidutil.open_path(hidutil.find(VID, 0x1BAB, interface=1)[0]["path"])
    _request(dev, [0x08, 0x01, 0x03, 0x00, 0x02, 0x00, 0x00], 1025)
    dev.read(1024, 500)
    _request(dev, [0x08, 0x02, 0x03, 0x00], 1025)
    assert dev.read(1024, 500)[3] == 2
    sim.poke("kb", "revert")
    _request(dev, [0x08, 0x02, 0x03, 0x00], 1025)
    assert dev.read(1024, 500)[3] == 1


def test_poke_revert_child_and_stuck_hardware(monkeypatch):
    sim = _sim(monkeypatch, {"name": "rx", "kind": "receiver",
                             "children": {2: {"pid": 0x1B66}, 3: {"pid": 0x1BAB, "stuck_hardware": True}}})
    dev = hidutil.open_path(hidutil.find(VID, 0x1BA6, interface=1)[0]["path"])
    for target in (0x0A, 0x0B):
        _request(dev, [target, 0x01, 0x03, 0x00, 0x02, 0x00, 0x00], 65)
        dev.read(64, 500)
    modes = {}
    for target in (0x08, 0x0A, 0x0B):
        _request(dev, [target, 0x02, 0x03, 0x00], 65)
        modes[target] = dev.read(64, 500)[3]
    assert modes == {0x08: 1, 0x0A: 2, 0x0B: 1}
    sim.poke("rx", "revert:2")
    _request(dev, [0x0A, 0x02, 0x03, 0x00], 65)
    assert dev.read(64, 500)[3] == 1


def test_silence_fail_writes_and_events(monkeypatch):
    sim = _sim(monkeypatch, {"name": "kb", "kind": "k100air"})
    path = hidutil.find(VID, 0x1BAB, interface=1)[0]["path"]
    sim.take_events()
    dev = hidutil.open_path(path)
    _request(dev, [0x08, 0x12], 1025)
    dev.read(1024, 500)
    sim.poke("kb", "silence")
    _request(dev, [0x08, 0x12], 1025)
    assert dev.read(1024, 500) == []
    sim.poke("kb", "unsilence")
    sim.poke("kb", "fail_writes")
    assert _request(dev, [0x08, 0x12], 1025) == -1
    assert dev.error() == "sim write error"
    dev.close()
    assert sim.take_events() == [
        {"op": "open", "dev": "kb"},
        {"op": "write", "dev": "kb", "len": 1025, "hex": "000812"},
        {"op": "read", "dev": "kb", "size": 1024, "timeout": 500},
        {"op": "write", "dev": "kb", "len": 1025, "hex": "000812"},
        {"op": "read", "dev": "kb", "size": 1024, "timeout": 500},
        {"op": "write", "dev": "kb", "len": 1025, "hex": "000812"},
        {"op": "close", "dev": "kb"},
    ]
    assert sim.take_events() == []


def test_silent_and_fail_writes_options(monkeypatch):
    _sim(monkeypatch, {"name": "lnp", "kind": "lnp", "silent": True},
         {"name": "lt", "kind": "lt100", "fail_writes": True})
    lnp = hidutil.open_path(hidutil.find(VID, 0x0C0B, usage_page=0xFFC0)[0]["path"])
    _request(lnp, [0x33, 0xFF], 65)
    assert lnp.read(17, 100) == []
    lt = hidutil.open_path(hidutil.find(VID, 0x0C23, usage_page=0xFFC0)[0]["path"])
    assert _request(lt, [0x33, 0xFF], 65) == -1
    assert lt.read(17, 100) == []


def test_pid_option_overrides_enumerated_product_id(monkeypatch):
    _sim(monkeypatch, {"name": "mouse", "kind": "ironclaw", "pid": 0x1B66})
    assert hidutil.hid.enumerate(VID, 0x1B4C) == []
    assert {d["product_id"] for d in hidutil.hid.enumerate(VID, 0x1B66)} == {0x1B66}


def test_open_fails_option(monkeypatch):
    sim = _sim(monkeypatch, {"name": "rx", "kind": "receiver", "open_fails": True})
    with pytest.raises(OSError, match="sim: open failed"):
        hidutil.open_path(hidutil.find(VID, 0x1BA6, interface=1)[0]["path"])
    assert sim.take_events() == []


def test_poke_unplug(monkeypatch):
    sim = _sim(monkeypatch, {"name": "lnp", "kind": "lnp"})
    path = hidutil.find(VID, 0x0C0B, usage_page=0xFFC0)[0]["path"]
    dev = hidutil.open_path(path)
    sim.poke("lnp", "unplug")
    assert hidutil.hid.enumerate(VID, 0) == []
    assert hidutil.report_lengths(path) == (0, 0)
    with pytest.raises(OSError, match="sim: device unplugged"):
        hidutil.open_path(path)
    assert _request(dev, [0x33, 0xFF], 65) == -1
    assert dev.error() == "sim write error"
    assert dev.read(17, 100) == []


def test_reject_set_prop_option_and_per_child_options(monkeypatch):
    _sim(monkeypatch, {"name": "rx", "kind": "receiver", "reject_set_prop": [0x03],
                       "children": {1: {"pid": 0x1B66, "reject_set_prop": [0x02], "reject_ping": True}}})
    dev = hidutil.open_path(hidutil.find(VID, 0x1BA6, interface=1)[0]["path"])

    def ask(payload):
        _request(dev, payload, 65)
        return dev.read(64, 500)[:5]

    assert ask([0x08, 0x01, 0x03, 0x00, 0x02, 0x00, 0x00])[2] == 9
    assert ask([0x08, 0x02, 0x03, 0x00])[3] == 1
    assert ask([0x09, 0x01, 0x03, 0x00, 0x02, 0x00, 0x00])[2] == 0
    assert ask([0x09, 0x01, 0x02, 0x00, 0x05, 0x00, 0x00])[2] == 9
    assert ask([0x09, 0x02, 0x02, 0x00]) == [0x01, 0x02, 0, 0xE8, 0x03]
    assert ask([0x09, 0x12])[2] == 9
    assert ask([0x08, 0x12])[2] == 0
