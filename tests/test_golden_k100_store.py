"""The K100 RGB AIR store in the golden world: the simulator's stored files, the two store
recordings checked against the hand-written packet list, and the script that records them."""
import json
from pathlib import Path

import pytest

from leanrgbcontrol import hidutil
from leanrgbcontrol import k100_store as ks
from leanrgbcontrol.storetrial import images as trial
from tests.golden import adapter_new
from tests.golden.runner import run_scenario
from tests.golden.scenarios import SCENARIOS
from tests.golden.usbsim import SimViolation, UsbSim
from tests.test_k100_store import BEFORE_WRITE, FIRMWARE, LEAVE, READ_BACK
from tests.test_k100_store import SCENARIOS as MODEL_RUNS

VID = hidutil.CORSAIR_VID
RECORDINGS = Path(__file__).parent / "golden" / "recordings"
YELLOW = (255, 255, 0)
NEW_RECORDINGS = ("k100air_store", "k100air_store_refused_firmware")


# The simulator's keyboard.

def _sim(monkeypatch, *world):
    sim = UsbSim(list(world) or [{"name": "kb", "kind": "k100air"}])
    sim.install(monkeypatch)
    return sim


def _open(pid=0x1BAB):
    return hidutil.open_path(hidutil.find(VID, pid, interface=1)[0]["path"])


def _ask(dev, hex_payload, length=1025):
    packet = bytes.fromhex("00" + hex_payload.replace(" ", ""))
    dev.write(packet + bytes(length - len(packet)))
    return bytes(dev.read(length - 1, 500))


def _write_packet(image, *, handle=1, length_field=136, extra=b"", report=1025):
    packet = bytes([0x00, 0x08, 0x06, handle]) + length_field.to_bytes(4, "little") + image + extra
    return packet + bytes(report - len(packet))


def _software_and_open(dev, resource="62 6D"):
    _ask(dev, "08 01 03 00 02 00 00")
    return _ask(dev, "08 0D 01 " + resource)


def test_k100air_has_firmware_and_both_files(monkeypatch):
    _sim(monkeypatch)
    dev = _open()
    assert _ask(dev, "08 02 13 00")[:7] == bytes.fromhex("000200" "050D5100")
    assert _ask(dev, "08 0D 01 61 6D")[2] == 3                     # hardware mode: busy, as the keyboard
    assert _software_and_open(dev, "61 6D")[2] == 0
    assert _ask(dev, "08 09 01")[3:9] == bytes.fromhex("080D08000000")
    reply = _ask(dev, "08 08 01")
    assert len(reply) == 1024 and reply[:3] == b"\x00\x08\x00" and reply[3:11] == trial.LAYER_LIST
    assert _ask(dev, "08 05 01 01")[2] == 0
    assert _ask(dev, "08 0D 01 62 6D")[2] == 0
    assert _ask(dev, "08 09 01")[3:9] == bytes.fromhex("080D88000000")
    assert _ask(dev, "08 08 01")[3:3 + 136] == trial.FACTORY_IMAGE
    assert _ask(dev, "08 0D 01 62 6D")[2] == 3                     # handle 1 already open
    _ask(dev, "08 05 01 01")
    assert _ask(dev, "08 0D 01 63 6D")[2] == 1                     # a file it does not have
    assert _ask(dev, "08 09 01")[2] == 1                           # nothing open on handle 1


def test_firmware_option(monkeypatch):
    _sim(monkeypatch, {"name": "kb", "kind": "k100air", "firmware": "050D5200"})
    assert _ask(_open(), "08 02 13 00")[3:7] == bytes.fromhex("050D5200")


def test_only_the_cabled_keyboard_has_files_and_firmware(monkeypatch):
    _sim(monkeypatch, {"name": "mouse", "kind": "ironclaw"},
         {"name": "rx", "kind": "receiver", "children": {1: {"pid": 0x1BAB, "per_led_endpoint": True}}})
    mouse = _open(0x1B4C)
    assert _ask(mouse, "08 02 13 00", 65)[2] == 5
    _ask(mouse, "08 01 03 00 02 00 00", 65)
    assert _ask(mouse, "08 0D 01 62 6D", 65)[2] == 3              # as before: not an endpoint it has
    rx = _open(0x1BA6)
    assert _ask(rx, "09 02 13 00", 65)[2] == 5
    assert _ask(rx, "09 09 01", 65)[2] == 5                        # as before: unknown command


def test_the_lighting_endpoint_is_answered_as_before(monkeypatch):
    sim = _sim(monkeypatch)
    dev = _open()
    _ask(dev, "08 01 03 00 02 00 00")
    assert _ask(dev, "08 0D 00 22")[2] == 0
    assert _ask(dev, "08 05 01 00")[2] == 0
    assert _ask(dev, "08 05 01 01")[2] == 3                       # nothing on handle 1: as before
    assert _ask(dev, "08 06 00 01 00 00 00 FF")[2] == 0           # handle 0 writes as before
    assert sim.violations == []


def _ready_for_write(dev):
    """Software mode, open 6D62 on handle 1, ask its length: the two packets a write must follow."""
    _software_and_open(dev)
    _ask(dev, "08 09 01")


@pytest.mark.parametrize("image", [trial.FACTORY_IMAGE, trial.static_image(YELLOW)])
def test_the_one_write_it_takes(monkeypatch, image):
    sim = _sim(monkeypatch)
    dev = _open()
    _ready_for_write(dev)
    dev.write(_write_packet(image))
    assert bytes(dev.read(1024, 500))[:3] == b"\x00\x06\x00"
    assert sim.node("kb").files[0x6D62] == image
    assert sim.node("kb").file_writes == 1
    assert sim.violations == []


def test_a_write_in_hardware_mode_is_answered_busy(monkeypatch):
    sim = _sim(monkeypatch)
    dev = _open()
    _ready_for_write(dev)
    sim.poke("kb", "revert")                # hardware mode without a packet between length and write
    dev.write(_write_packet(trial.static_image(YELLOW)))
    assert bytes(dev.read(1024, 500))[2] == 3
    assert sim.node("kb").files[0x6D62] == trial.FACTORY_IMAGE
    assert sim.node("kb").file_writes == 0


NOT_PROVEN = [
    trial.FACTORY_IMAGE[:50] + bytes([trial.FACTORY_IMAGE[50] ^ 1]) + trial.FACTORY_IMAGE[51:],  # other list
    bytes([0x22, 0x00, 0x05]) + trial.FACTORY_IMAGE[3:],                                         # other header
]


@pytest.mark.parametrize("packet, why", [
    (_write_packet(NOT_PROVEN[0]), "not one of the two proven images"),
    (_write_packet(NOT_PROVEN[1]), "not one of the two proven images"),
    (_write_packet(trial.FACTORY_IMAGE, length_field=137), "length field 137"),
    (_write_packet(trial.FACTORY_IMAGE, extra=b"\x01"), "after the 136 bytes"),
    (_write_packet(trial.FACTORY_IMAGE, handle=2), "handle 2"),
    (_write_packet(trial.FACTORY_IMAGE, report=1024), "one output report"),
    (b"\x00\x09" + _write_packet(trial.FACTORY_IMAGE)[2:], "one 08 packet"),
    (bytes.fromhex("000807010000") + bytes(1019), "command 07 to handle 1"),
])
def test_anything_else_that_could_write_a_stored_file_fails_loudly(monkeypatch, packet, why):
    sim = _sim(monkeypatch)
    dev = _open()
    _software_and_open(dev)
    with pytest.raises(SimViolation, match=why):
        dev.write(packet)
    assert sim.violations and why in sim.violations[0]
    assert sim.node("kb").files[0x6D62] == trial.FACTORY_IMAGE


@pytest.mark.parametrize("between", [
    None,                                    # open, then the write with no length request
    "08 02 03 00",                           # open, length, a mode read, then the write
    "08 12",                                 # open, length, a ping, then the write
    "08 08 01",                              # open, length, a read, then the write
])
def test_a_write_not_right_after_the_open_and_its_length_fails_loudly(monkeypatch, between):
    sim = _sim(monkeypatch)
    dev = _open()
    _software_and_open(dev)
    if between is not None:
        _ask(dev, "08 09 01")
        _ask(dev, between)
    with pytest.raises(SimViolation, match="not right after the open of 6D62"):
        dev.write(_write_packet(trial.static_image(YELLOW)))
    assert sim.violations and "not right after" in sim.violations[0]
    assert sim.node("kb").files[0x6D62] == trial.FACTORY_IMAGE
    assert sim.node("kb").file_writes == 0


def test_a_write_to_handle_1_open_on_another_file_fails_loudly(monkeypatch):
    sim = _sim(monkeypatch)
    dev = _open()
    _software_and_open(dev, "61 6D")
    with pytest.raises(SimViolation, match="not open on 6D62"):
        dev.write(_write_packet(trial.FACTORY_IMAGE))
    assert sim.node("kb").file_writes == 0


def test_a_write_to_handle_1_through_the_receiver_or_on_the_mouse_fails_loudly(monkeypatch):
    sim = _sim(monkeypatch, {"name": "mouse", "kind": "ironclaw"},
               {"name": "rx", "kind": "receiver", "children": {1: {"pid": 0x1BAB, "per_led_endpoint": True}}})
    first_part = bytes.fromhex("0008060188000000") + trial.FACTORY_IMAGE[:57]       # one 65-byte report
    with pytest.raises(SimViolation, match="no stored files"):
        _open(0x1B4C).write(first_part)
    packet = bytearray(first_part)
    packet[1] = 0x09
    with pytest.raises(SimViolation):
        _open(0x1BA6).write(bytes(packet))
    assert len(sim.violations) == 2


@pytest.mark.parametrize("timeout", [0, -1, 0.5])
def test_a_read_below_1_ms_fails_loudly(monkeypatch, timeout):
    sim = _sim(monkeypatch)
    with pytest.raises(SimViolation, match="time-out"):
        _open().read(1024, timeout)
    assert sim.violations


# The two recordings.

def _recording(name):
    return json.loads((RECORDINGS / f"{name}.json").read_text(encoding="utf-8"))


def _store_step(recording):
    steps = [step for step in recording["steps"] if step["step"][0] == "store_effect"]
    assert len(steps) == 1
    return steps[0]


def _payloads(io):
    """The written packets, report id removed; small ones without trailing zeros, as test_k100_store has them."""
    out = []
    for event in io:
        if event["op"] != "write":
            continue
        assert event["len"] == 1025
        packet = bytes.fromhex(event["hex"])
        assert packet[0] == 0x00
        payload = packet[1:]
        out.append(payload + bytes(1024 - len(payload)) if payload[1] == 0x06 else payload)
    return out


def _write_payload(image):
    payload = bytes.fromhex("08060188000000") + image
    return payload + bytes(1024 - len(payload))


def test_the_store_recording_sends_the_hand_written_packet_list(tmp_path):
    step = _store_step(_recording("k100air_store"))
    assert step["step"] == ["store_effect", "k100air", "static", list(YELLOW)]
    assert step["raised"] is None
    sent = _payloads(step["io"])
    assert sent == BEFORE_WRITE + [_write_payload(trial.static_image(YELLOW))] + READ_BACK + LEAVE
    # the same list test_store_packet_list writes out by hand for the keyboard model
    assert sent == MODEL_RUNS["store"](tmp_path).payloads
    assert sum(1 for packet in sent if packet[1] == 0x06) == 1
    io = step["io"]
    assert io[0] == {"op": "open", "dev": "kb"} and io[-1] == {"op": "close", "dev": "kb"}
    assert all(event["timeout"] >= 1 for event in io if event["op"] == "read")


def test_the_refused_firmware_recording_sends_the_firmware_question_and_the_leave(tmp_path):
    step = _store_step(_recording("k100air_store_refused_firmware"))
    assert step["step"] == ["store_effect", "k100air", "static", list(YELLOW)]
    assert step["raised"] is None
    assert _payloads(step["io"]) == FIRMWARE + LEAVE
    assert _payloads(step["io"]) == MODEL_RUNS["firmware-5.13.82"](tmp_path).payloads


def test_the_store_recordings_put_the_keyboard_back_as_the_engine_does():
    for name in NEW_RECORDINGS:
        ops = [step["step"][0] for step in _recording(name)["steps"]]
        assert ops == ["detect", "set_color", "store_effect", "release", "set_color"]


def test_what_the_two_store_scenarios_did(monkeypatch, tmp_path):
    run_scenario(SCENARIOS["k100air_store"], adapter_new, monkeypatch, tmp_path)
    [result] = adapter_new.store_results
    assert (result.verdict, result.found, result.written, result.write_status) == (ks.STORED, "FFFF00", True, 0)
    assert UsbSim.active.node("kb").files[0x6D62] == trial.static_image(YELLOW)
    assert UsbSim.active.node("kb").file_writes == 1
    assert UsbSim.active.violations == []
    assert list(tmp_path.iterdir()) == []

    run_scenario(SCENARIOS["k100air_store_refused_firmware"], adapter_new, monkeypatch, tmp_path)
    [result] = adapter_new.store_results
    assert (result.verdict, result.written) == (ks.REFUSED, False)
    assert result.reason == "firmware 5.13.81 needed, this keyboard has 5.13.82"
    assert UsbSim.active.node("kb").files[0x6D62] == trial.FACTORY_IMAGE
    assert UsbSim.active.violations == []


def test_a_violation_in_a_store_step_is_not_recorded_but_fails(monkeypatch, tmp_path):
    """The store session turns errors into results; the adapter makes a SimViolation fail the run."""
    scenario = {"world": [{"name": "kb", "kind": "k100air"}],
                "settings": {}, "steps": [["detect"], ["store_effect", "k100air", "static", list(YELLOW)]]}

    def breaks_the_rule(self, args):
        raise SimViolation("planted")

    monkeypatch.setattr("tests.golden.usbsim._BragiNode.write_file", breaks_the_rule)
    with pytest.raises(SimViolation, match="planted"):
        run_scenario(scenario, adapter_new, monkeypatch, tmp_path)


# The script that records new scenarios.

def test_record_new_refuses_an_existing_recording(tmp_path, capsys):
    from tests.golden import record_new

    for name in ("k100air_store", "desk"):
        existing = tmp_path / f"{name}.json"
        existing.write_bytes(b"untouched")
        assert record_new.main([name], recordings=tmp_path) == 1
        assert existing.read_bytes() == b"untouched"
    assert "exists" in capsys.readouterr().err


def test_record_new_refuses_an_unknown_scenario_and_bad_arguments(tmp_path):
    from tests.golden import record_new

    assert record_new.main(["no_such_scenario"], recordings=tmp_path) == 2
    assert record_new.main([], recordings=tmp_path) == 2
    assert list(tmp_path.iterdir()) == []


@pytest.mark.parametrize("name", NEW_RECORDINGS)
def test_record_new_writes_what_is_committed(tmp_path, name):
    from tests.golden import record_new

    assert record_new.main([name], recordings=tmp_path) == 0
    assert json.loads((tmp_path / f"{name}.json").read_text(encoding="utf-8")) == _recording(name)
    assert [p.name for p in tmp_path.iterdir()] == [f"{name}.json"]


def test_record_new_is_not_a_test_module():
    source = (Path(__file__).parent / "golden" / "record_new.py").read_text(encoding="utf-8")
    assert "def test" not in source
    assert 'if __name__ == "__main__":' in source
