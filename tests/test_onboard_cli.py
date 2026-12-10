"""The survey's command line: start-up checks, exit codes and the saved reports."""
import ast
import hashlib
import json
import logging
import sys
import uuid
from pathlib import Path

import pytest

from leanrgbcontrol import catalog, instance, names
from leanrgbcontrol import wire_bragi as wb
from leanrgbcontrol.onboard import __main__ as cli
from leanrgbcontrol.onboard import guard
from leanrgbcontrol.onboard.guard import NEVER_OPEN
from tests.onboard_fake import GET, OPEN, SET, FakeClock, FakeDevice

K100_LIGHTING = bytes([0x12, 0x00]) + bytes(i % 256 for i in range(411))
K100_RESOURCES = {0x22: K100_LIGHTING, 0x01: bytes(range(18)), 0x2E: bytes(range(70)), 0x02: bytes(135)}
IRONCLAW_RESOURCES = {0x01: bytes(range(18)), 0x02: bytes(40)}
LENGTHS = {"k100air": (1025, 1025), "ironclaw": (65, 65)}


class World:
    """Everything outside the tool, replaced: the HID bus with one fake device, the mutex, the clock."""

    def __init__(self, tmp_path, device_key="ironclaw", *, resources=None, lengths=None, matches=1,
                 mutex_free=True, known_passed=True, missing_status=1):
        product = next(p for p in catalog.PRODUCTS if p.key == device_key)
        self.device_key = device_key
        self.pid = product.cable_ids[0]
        self.lengths = lengths or LENGTHS[device_key]
        self.clock = FakeClock()
        report_len = 1024 if device_key == "k100air" else 64
        self.device = FakeDevice(report_len=report_len, out_len=self.lengths[1], clock=self.clock,
                                 resources=resources if resources is not None else
                                 (K100_RESOURCES if device_key == "k100air" else IRONCLAW_RESOURCES),
                                 missing_status=missing_status)
        self.device.properties[0x12] = self.pid
        self.matches = matches
        self.mutex_free = mutex_free
        self.mutex_taken = 0
        self.mutex_released = 0
        self.opened = []
        self.lookups = []
        self.out = tmp_path / "out"
        self.set_flag = None                         # what the tool's Ctrl+C handler would call
        self.ctrl_c_restored = 0
        self.deps = cli.Deps(
            find=self.find, report_lengths=self.report_lengths, open_path=self.open_path,
            take_mutex=self.take_mutex, default_out=lambda device, stage: self.out,
            clock=self.clock, sleep=lambda seconds: None, on_ctrl_c=self.on_ctrl_c,
        )
        if known_passed:
            self.add_report(tmp_path / "earlier-known", "known", device_key, True)

    @staticmethod
    def add_report(folder, stage, device, passed):
        World.add_full_report(folder, stage=stage, device=device, passed=passed, stopped=None, mode_after=1)

    @staticmethod
    def add_full_report(folder, **fields):
        """An earlier report.json holding exactly `fields`."""
        folder.mkdir(parents=True)
        (folder / "report.json").write_text(json.dumps(fields), encoding="utf-8")

    def on_ctrl_c(self, set_flag):
        self.set_flag = set_flag

        def restore():
            self.ctrl_c_restored += 1
        return restore

    def ctrl_c(self):
        self.set_flag()

    def find(self, vid, pid, *, interface=None, usage_page=None, usage=None):
        self.lookups.append((vid, pid, interface, usage_page, usage))
        if pid != self.pid:
            return []
        return [{"path": f"path-{n}".encode(), "product_id": pid} for n in range(self.matches)]

    def report_lengths(self, path):
        return self.lengths

    def open_path(self, path):
        self.opened.append(path)
        return self.device

    def take_mutex(self):
        if not self.mutex_free:
            return None
        self.mutex_taken += 1

        def release():
            self.mutex_released += 1
        return release

    def run(self, *argv):
        return cli.main(list(argv), deps=self.deps)


def assert_refused(world, code):
    assert code == 2
    assert world.device.writes == []
    assert world.opened == []


# Refusals before anything is sent

def test_tool_mutex_names_come_from_names(monkeypatch):
    new = f"Local\\LeanRGBControl-test-{uuid.uuid4().hex}-tool"
    monkeypatch.setattr(names, "INSTANCE_MUTEX", new)
    release = cli.take_mutex()
    assert release is not None
    try:
        assert instance.create_mutex(new) == (instance.EXISTS, None)
    finally:
        release()
    assert not hasattr(cli, "MUTEX_NAME")


def test_refused_while_the_tray_app_holds_the_mutex(tmp_path, capsys):
    world = World(tmp_path, mutex_free=False)
    assert_refused(world, world.run("props", "--device", "ironclaw"))
    assert "the tray app is running; quit it first" in capsys.readouterr().err
    assert world.lookups == []


def test_refused_when_the_device_is_not_found(tmp_path, capsys):
    world = World(tmp_path, matches=0)
    assert_refused(world, world.run("props", "--device", "ironclaw"))
    assert "not connected by cable" in capsys.readouterr().err
    assert world.mutex_released == world.mutex_taken == 1


def test_refused_when_the_device_is_found_twice(tmp_path, capsys):
    world = World(tmp_path, matches=2)
    assert_refused(world, world.run("props", "--device", "ironclaw"))
    assert "found more than once" in capsys.readouterr().err


def test_device_lookup_uses_the_catalogue_match_and_never_the_receiver(tmp_path):
    world = World(tmp_path, "k100air")
    assert world.run("props", "--device", "k100air") == 0
    assert world.lookups == [(catalog.VENDOR_ID, 0x1BAB, 1, 0xFF42, 1)]
    assert all(lookup[1] not in catalog.RECEIVER_IDS for lookup in world.lookups)


@pytest.mark.parametrize("lengths", [(0, 65), (65, 0), (0, 0)])
def test_refused_when_a_report_length_is_0(tmp_path, capsys, lengths):
    world = World(tmp_path, lengths=lengths)
    assert_refused(world, world.run("props", "--device", "ironclaw"))


def test_refused_when_k100_lengths_are_unexpected_for_known(tmp_path, capsys):
    world = World(tmp_path, "k100air", lengths=(1025, 65))
    assert_refused(world, world.run("known", "--device", "k100air"))
    err = capsys.readouterr().err
    assert "1025" in err and "65" in err


def test_unexpected_lengths_are_allowed_for_props(tmp_path):
    world = World(tmp_path, "k100air", lengths=(1025, 65))
    world.device = FakeDevice(report_len=1024, out_len=65, clock=world.clock)
    assert world.run("props", "--device", "k100air") == 0
    report = json.loads((world.out / "report.json").read_text(encoding="utf-8"))
    assert (report["input_report_length"], report["output_report_length"]) == (1025, 65)


@pytest.mark.parametrize("marker", ["folder", "file"])
def test_refused_when_the_output_folder_is_inside_a_git_repository(tmp_path, capsys, marker):
    repo = tmp_path / "repo"
    repo.mkdir()
    if marker == "folder":
        (repo / ".git").mkdir()
    else:
        (repo / ".git").write_text("gitdir: elsewhere\n", encoding="utf-8")
    world = World(tmp_path)
    out = repo / "sub" / "survey"
    assert_refused(world, world.run("props", "--device", "ironclaw", "--out", str(out)))
    assert "git" in capsys.readouterr().err
    assert not (repo / "sub").exists()


def test_refused_when_the_output_folder_already_holds_files(tmp_path):
    world = World(tmp_path)
    world.out.mkdir()
    (world.out / "report.txt").write_text("earlier run\n", encoding="utf-8")
    assert_refused(world, world.run("props", "--device", "ironclaw"))
    assert (world.out / "report.txt").read_text(encoding="utf-8") == "earlier run\n"


@pytest.mark.parametrize("ids", ["06", "24", "100", "zz", "22,3b", "", "22,,01"])
def test_refused_ids(tmp_path, ids):
    world = World(tmp_path)
    assert_refused(world, world.run("read", "--device", "ironclaw", "--ids", ids))
    assert world.mutex_taken == 0


@pytest.mark.parametrize("argv", [
    ["read", "--device", "ironclaw"],
    ["dump", "--device", "ironclaw"],
    ["props"],
    ["props", "--device", "receiver"],
    ["props", "--device", "ironclaw", "--ids", "22"],
])
def test_refused_arguments(tmp_path, argv):
    world = World(tmp_path)
    assert_refused(world, world.run(*argv))
    assert world.mutex_taken == 0


@pytest.mark.parametrize("device, ids", [
    ("k100air", "6d66"), ("k100air", "100"), ("k100air", "656d"), ("k100air", "6d60,6d5f"),
    ("ironclaw", "6d60"), ("ironclaw", "22,6d65"),
])
def test_refused_ids_above_ff(tmp_path, device, ids):
    world = World(tmp_path, device)
    assert_refused(world, world.run("read", "--device", device, "--ids", ids))
    assert world.mutex_taken == 0


def test_the_keyboard_reads_the_listed_files(tmp_path, capsys):
    files = {0x6D60: bytes(range(200)), 0x6D65: bytes(range(50, 90))}
    world = World(tmp_path, "k100air", resources=files)
    assert world.run("read", "--device", "k100air", "--ids", "6d60,6d65") == 0
    assert (world.out / "res-6D60.bin").read_bytes() == files[0x6D60]
    assert (world.out / "res-6D65.bin").read_bytes() == files[0x6D65]
    report = json.loads((world.out / "report.json").read_text(encoding="utf-8"))
    assert [r["resource"] for r in report["resources"]] == ["6D60", "6D65"]
    assert [r["file"] for r in report["resources"]] == ["res-6D60.bin", "res-6D65.bin"]
    opened = [p[4] | (p[5] << 8) for p in world.device.writes if p[1:3] == bytes([0x08, OPEN])]
    assert opened == [0x6D60, 0x6D60, 0x6D65, 0x6D65]
    row = next(line for line in (world.out / "report.txt").read_text(encoding="utf-8").splitlines()
               if line.startswith("6D60"))
    assert row.split()[:2] == ["6D60", "0"] and "complete" in row and "200" in row
    assert "6D60: 200 complete" in capsys.readouterr().out


def test_ids_accept_hex_in_either_case(tmp_path):
    world = World(tmp_path, resources={0x2E: bytes(10), 0x01: bytes(5)})
    assert world.run("read", "--device", "ironclaw", "--ids", "2e,01") == 0
    report = json.loads((world.out / "report.json").read_text(encoding="utf-8"))
    assert [r["resource"] for r in report["resources"]] == ["002E", "0001"]


def test_nothing_is_created_when_a_check_fails(tmp_path):
    world = World(tmp_path, matches=0)
    world.run("props", "--device", "ironclaw")
    assert not world.out.exists()


# Runs and their reports

def test_the_report_names_the_tool(tmp_path):
    world = World(tmp_path)
    assert world.run("props", "--device", "ironclaw") == 0
    report = json.loads((world.out / "report.json").read_text(encoding="utf-8"))
    assert report["tool"] == "leanrgbcontrol.onboard (read only)"


def test_props_run_writes_reports(tmp_path, capsys):
    world = World(tmp_path)
    assert world.run("props", "--device", "ironclaw") == 0
    files = sorted(p.name for p in world.out.iterdir())
    assert files == ["report.json", "report.txt"]
    report = json.loads((world.out / "report.json").read_text(encoding="utf-8"))
    assert len(report["properties"]) == 256
    assert report["properties"][0x12]["status"] == 0
    assert report["properties"][0x12]["reply"].startswith("080200" + "4c1b")
    assert report["stage"] == "props" and report["device"] == "ironclaw"
    text = (world.out / "report.txt").read_text(encoding="utf-8")
    assert "product id" in text.lower() and "1B4C" in text
    out = capsys.readouterr().out
    assert str(world.out) in out
    assert len(out.splitlines()) <= 32
    assert world.device.closed


def test_known_run_writes_bin_files_and_hashes(tmp_path, capsys):
    world = World(tmp_path, "k100air")
    assert world.run("known", "--device", "k100air") == 0
    report = json.loads((world.out / "report.json").read_text(encoding="utf-8"))
    assert report["passed"] is True
    for number, contents in K100_RESOURCES.items():
        path = world.out / f"res-{number:04X}.bin"
        assert path.read_bytes() == contents
        entry = next(r for r in report["resources"] if r["resource"] == f"{number:04X}")
        assert entry["sha256"] == hashlib.sha256(contents).hexdigest()
        assert entry["file"] == path.name
        assert entry["complete"] is True and entry["bytes_read"] == len(contents)
    text = (world.out / "report.txt").read_text(encoding="utf-8")
    assert "PASSED" in text
    assert hashlib.sha256(K100_LIGHTING).hexdigest() in text
    assert "PASSED" in capsys.readouterr().out


def keyboard_as_observed(tmp_path):
    """The K100 RGB AIR as it behaved on the first run on hardware (2026-12-02)."""
    world = World(tmp_path, "k100air", resources={0x02: bytes(range(135)), 0x22: bytes(414), 0x2E: bytes(42)})
    world.device.refuse_read(0x22, 9)
    world.device.refuse_read(0x2E, 1)
    return world


def test_the_keyboard_as_observed_passes_known_with_exit_0(tmp_path, capsys):
    world = keyboard_as_observed(tmp_path)
    assert world.run("known", "--device", "k100air") == 0
    assert sorted(p.name for p in world.out.glob("*.bin")) == ["res-0002.bin"]
    report = json.loads((world.out / "report.json").read_text(encoding="utf-8"))
    assert report["passed"] is True
    entry = next(r for r in report["resources"] if r["resource"] == "0022")
    assert entry["state"] == "not readable" and entry["unreadable_status"] == 9
    assert entry["length"] == 414 and entry["sha256"] is None and entry["file"] is None
    text = (world.out / "report.txt").read_text(encoding="utf-8")
    row = next(line for line in text.splitlines() if line.startswith("0022"))
    assert "not readable (status 9)" in row and "partial" not in row
    assert "not readable (status 1)" in next(line for line in text.splitlines() if line.startswith("002E"))
    assert "PASSED" in capsys.readouterr().out


def test_read_over_a_not_readable_and_a_readable_resource_exits_0(tmp_path):
    world = keyboard_as_observed(tmp_path)
    assert world.run("read", "--device", "k100air", "--ids", "22,02") == 0
    report = json.loads((world.out / "report.json").read_text(encoding="utf-8"))
    assert [r["state"] for r in report["resources"]] == ["not readable", "complete"]
    assert report["stopped"] is None
    assert sorted(p.name for p in world.out.glob("*.bin")) == ["res-0002.bin"]


def test_a_second_copy_that_is_not_readable_exits_3(tmp_path):
    world = World(tmp_path, resources={0x30: bytes(150), 0x02: bytes(10)})
    world.device.answer_status(wb.CMD_READ_HANDLE, 9, after=3)   # only the second copy's first read
    assert world.run("read", "--device", "ironclaw", "--ids", "30,02") == 3
    report = json.loads((world.out / "report.json").read_text(encoding="utf-8"))
    assert "0030" in report["stopped"] and "not readable (status 9)" in report["stopped"]
    assert [r["resource"] for r in report["resources"]] == ["0030"]
    assert report["resources"][0]["state"] == "partial"
    row = next(line for line in (world.out / "report.txt").read_text(encoding="utf-8").splitlines()
               if line.startswith("0030"))
    assert "copies differ" not in row and "second copy not readable (status 9)" in row
    assert world.device.mode == wb.MODE_HARDWARE


def test_known_without_the_lighting_resource_exits_3(tmp_path, capsys):
    world = World(tmp_path, resources={0x02: bytes(40)})
    assert world.run("known", "--device", "ironclaw") == 3
    assert "FAILED" in (world.out / "report.txt").read_text(encoding="utf-8")
    assert "FAILED" in capsys.readouterr().out


def test_report_json_holds_no_chunk_data(tmp_path):
    marker = bytes([0xC3, 0x5A, 0x96, 0x71, 0xE8, 0x2D])
    contents = marker * 50
    world = World(tmp_path, resources={0x01: bytes(18), 0x30: contents})
    assert world.run("read", "--device", "ironclaw", "--ids", "30,01") == 0
    assert (world.out / "res-0030.bin").read_bytes() == contents
    for name in ("report.json", "report.txt"):
        text = (world.out / name).read_text(encoding="utf-8").lower()
        for form in (marker.hex(), marker.hex(" "), marker[:3].hex(), marker[3:].hex()):
            assert form not in text, (name, form)
    report = json.loads((world.out / "report.json").read_text(encoding="utf-8"))
    chunks = report["resources"][0]["chunks"]
    assert chunks and all(len(chunk) == 2 for chunk in chunks)


def test_report_json_keeps_at_most_nine_bytes_of_any_reply(tmp_path):
    world = World(tmp_path, "k100air")
    assert world.run("props", "--device", "k100air") == 0
    report = json.loads((world.out / "report.json").read_text(encoding="utf-8"))
    for entry in report["properties"]:
        assert len(bytes.fromhex(entry["reply"])) <= 9
        assert entry["reply_size"] == 1024
    assert report["properties"][0x12]["reply"] == "080200ab1b00000000"      # 08 02 00, then 1BAB, then zeros
    world = World(tmp_path / "second", "k100air")
    assert world.run("known", "--device", "k100air") == 0
    report = json.loads((world.out / "report.json").read_text(encoding="utf-8"))
    for entry in report["resources"]:
        assert len(bytes.fromhex(entry["length_reply"])) == 9
        assert entry["length_reply_size"] == 1024


def test_differing_copies_are_shown_as_such(tmp_path):
    world = World(tmp_path, resources={0x30: bytes(range(100))})
    real_write = world.device.write
    opens_seen = []

    def change_between_copies(packet):
        if packet[2] == OPEN:
            opens_seen.append(packet)
            if len(opens_seen) == 2:
                world.device.resources[0x30] = bytes(100)
        return real_write(packet)

    world.device.write = change_between_copies
    assert world.run("read", "--device", "ironclaw", "--ids", "30") == 0
    report = json.loads((world.out / "report.json").read_text(encoding="utf-8"))
    entry = report["resources"][0]
    assert entry["state"] == "copies differ" and entry["complete"] is False
    assert (entry["second_open_status"], entry["second_close_status"]) == (0, 0)
    text = (world.out / "report.txt").read_text(encoding="utf-8")
    assert "copies differ" in text and "partial" not in text


def test_the_report_counts_leave_steps_without_a_reply(tmp_path):
    world = World(tmp_path)
    probed = 0x40 - len([n for n in NEVER_OPEN if n < 0x40])           # 55
    world.device.drop_reply(wb.CMD_CLOSE_HANDLE, after=3 + 2 * probed)  # enter, two closes per number; then leave
    assert world.run("probe1", "--device", "ironclaw") == 0
    report = json.loads((world.out / "report.json").read_text(encoding="utf-8"))
    assert report["leave_unanswered"] == 1
    assert "Leave steps without a reply: 1" in (world.out / "report.txt").read_text(encoding="utf-8")


def test_props_report_says_values_are_matched_by_order(tmp_path):
    world = World(tmp_path)
    assert world.run("props", "--device", "ironclaw") == 0
    text = (world.out / "report.txt").read_text(encoding="utf-8")
    assert "matched to requests by order" in text


def test_probe_run_writes_no_bin_files(tmp_path):
    world = World(tmp_path)
    assert world.run("probe1", "--device", "ironclaw") == 0
    assert not list(world.out.glob("*.bin"))
    report = json.loads((world.out / "report.json").read_text(encoding="utf-8"))
    assert [r["resource"] for r in report["resources"]] == [f"{n:04X}" for n in range(0x40)]


def test_probe2_covers_40_to_ff(tmp_path):
    world = World(tmp_path)
    assert world.run("probe2", "--device", "ironclaw") == 0
    report = json.loads((world.out / "report.json").read_text(encoding="utf-8"))
    assert [r["resource"] for r in report["resources"]] == [f"{n:04X}" for n in range(0x40, 0x100)]


def test_exit_3_when_a_stop_rule_fired(tmp_path, capsys):
    world = World(tmp_path)
    world.device.answer_status(OPEN, 2, after=1)
    assert world.run("probe1", "--device", "ironclaw") == 3
    report = json.loads((world.out / "report.json").read_text(encoding="utf-8"))
    assert "0001" in report["stopped"] and report["mode_after"] == wb.MODE_HARDWARE
    assert "0001" in capsys.readouterr().out


def test_exit_4_when_hardware_mode_is_not_confirmed(tmp_path):
    world = World(tmp_path)
    world.device.answer_status(SET, 5, after=1)          # the set to hardware in the leave sequence
    assert world.run("probe1", "--device", "ironclaw") == 4
    report = json.loads((world.out / "report.json").read_text(encoding="utf-8"))
    assert report["mode_after"] == wb.MODE_SOFTWARE


def test_exit_0_for_a_clean_probe(tmp_path):
    world = World(tmp_path)
    assert world.run("probe1", "--device", "ironclaw") == 0
    assert world.device.mode == wb.MODE_HARDWARE
    assert world.device.closed


def test_the_link_gets_the_lengths_found(tmp_path, monkeypatch):
    seen = []
    real = cli.GuardedLink

    def spy(device, *, in_len, out_len):
        seen.append((in_len, out_len))
        return real(device, in_len=in_len, out_len=out_len)

    monkeypatch.setattr(cli, "GuardedLink", spy)
    world = World(tmp_path, "k100air")
    world.run("known", "--device", "k100air")
    assert seen == [(1025, 1025)]


def test_the_mutex_is_released_at_the_end(tmp_path):
    world = World(tmp_path)
    assert world.run("known", "--device", "ironclaw") == 0
    assert world.mutex_taken == 1 and world.mutex_released == 1


def test_the_mutex_is_released_after_an_error(tmp_path):
    world = World(tmp_path)

    def failing_open(path):
        raise OSError("open failed")

    world.deps.open_path = failing_open
    assert world.run("known", "--device", "ironclaw") == 2
    assert world.mutex_taken == 1 and world.mutex_released == 1


def test_the_mutex_is_released_after_ctrl_c_during_the_checks(tmp_path):
    world = World(tmp_path)

    def interrupted(path):
        raise KeyboardInterrupt

    world.deps.report_lengths = interrupted
    with pytest.raises(KeyboardInterrupt):
        world.run("known", "--device", "ironclaw")
    assert world.mutex_taken == 1 and world.mutex_released == 1
    assert world.opened == [] and world.device.writes == []


def broken_report_write(*args, **kwargs):
    raise RuntimeError("disk full at C:\\private\\path")


def test_a_failed_report_write_still_gives_the_summary_and_exit_3(tmp_path, monkeypatch, capsys):
    world = World(tmp_path)
    monkeypatch.setattr(cli.report, "write", broken_report_write)
    assert world.run("known", "--device", "ironclaw") == 3
    out, err = capsys.readouterr()
    assert "the report could not be written: RuntimeError" in err
    assert "private" not in out + err
    assert "Saved in" in out and "PASSED" in out
    assert world.mutex_released == 1 and world.device.closed and world.ctrl_c_restored == 1


def test_a_failed_report_write_keeps_exit_4(tmp_path, monkeypatch):
    world = World(tmp_path)
    world.device.answer_status(SET, 5, after=1)
    monkeypatch.setattr(cli.report, "write", broken_report_write)
    assert world.run("probe1", "--device", "ironclaw") == 4


# The mouse: a missing resource answers 3, and a control open tells it from a stuck device

def opened_numbers(device):
    """The resource number of every open written, in order."""
    return [p[4] | (p[5] << 8) for p in device.writes if p[1:3] == bytes([0x08, OPEN])]


def test_the_mouses_known_checks_missing_numbers_and_exits_0(tmp_path):
    world = World(tmp_path, missing_status=3, known_passed=False)
    assert world.run("known", "--device", "ironclaw") == 0
    report = json.loads((world.out / "report.json").read_text(encoding="utf-8"))
    assert report["passed"] is True
    entries = {r["resource"]: r for r in report["resources"]}
    assert entries["0022"]["control_open_status"] == 0
    assert entries["0001"]["control_open_status"] is None


def test_the_mouse_as_observed_passes_known_with_exit_0(tmp_path, capsys):
    """2026-12-10 on hardware: 01 opens but answers its length request with status 1; 02 holds 10 bytes."""
    world = World(tmp_path, resources={0x01: bytes(18), 0x02: bytes(range(10))}, missing_status=3,
                  known_passed=False)
    world.device.refuse_length(0x01, 1)
    assert world.run("known", "--device", "ironclaw") == 0
    report = json.loads((world.out / "report.json").read_text(encoding="utf-8"))
    assert report["passed"] is True and report["stopped"] is None and report["mode_after"] == 1
    entries = {r["resource"]: r for r in report["resources"]}
    assert entries["0001"]["open_status"] == 0 and entries["0001"]["length"] is None
    assert entries["0001"]["note"] == "length unreadable"
    assert entries["0002"]["length"] == 10 and entries["0002"]["complete"] is True
    assert "PASSED" in capsys.readouterr().out


def test_the_mouse_as_observed_runs_probe1_to_the_end_with_exit_0(tmp_path, capsys):
    """2026-12-10 on hardware: probe1 stopped at 0001, whose length request is answered with status 1."""
    world = World(tmp_path, resources={0x01: bytes(18), 0x02: bytes(range(10))}, missing_status=3)
    world.device.refuse_length(0x01, 1)
    assert world.run("probe1", "--device", "ironclaw") == 0
    report = json.loads((world.out / "report.json").read_text(encoding="utf-8"))
    assert report["stopped"] is None and report["mode_after"] == 1
    entries = {r["resource"]: r for r in report["resources"]}
    assert entries["0001"]["open_status"] == 0 and entries["0001"]["length"] is None
    assert entries["0001"]["note"] == "length unreadable"
    assert entries["0002"]["length"] == 10
    assert "0001: ?" in capsys.readouterr().out


def test_the_mouses_probe2_goes_on_past_a_refused_length_too(tmp_path):
    world = World(tmp_path, resources={0x01: bytes(18), 0x02: bytes(range(10)), 0x40: bytes(5)},
                  missing_status=3)
    world.device.refuse_length(0x40, 1)
    assert world.run("probe2", "--device", "ironclaw") == 0
    report = json.loads((world.out / "report.json").read_text(encoding="utf-8"))
    assert report["stopped"] is None
    first = report["resources"][0]
    assert first["resource"] == "0040" and first["open_status"] == 0 and first["length"] is None


def test_the_keyboards_probe_still_stops_on_a_refused_length(tmp_path):
    world = World(tmp_path, "k100air")
    world.device.refuse_length(0x01, 1)
    assert world.run("probe1", "--device", "k100air") == 3
    report = json.loads((world.out / "report.json").read_text(encoding="utf-8"))
    assert report["stopped"] == "resource 0001: the length request was answered with status 1"


def test_only_the_mouses_probes_go_on_past_a_refused_length():
    assert cli.REFUSED_LENGTH_GOES_ON == ("ironclaw",)


def test_the_mouses_probe1_uses_02_as_control(tmp_path):
    world = World(tmp_path, missing_status=3)
    assert world.run("probe1", "--device", "ironclaw") == 0
    opened = opened_numbers(world.device)
    assert opened.count(0x02) == 54          # 02 itself, and the control for each of the 53 missing
    assert opened.count(0x01) == 1


def test_the_keyboard_sends_no_control(tmp_path):
    world = World(tmp_path, "k100air", resources={0x22: K100_LIGHTING, 0x01: bytes(range(18)), 0x02: bytes(135)},
                  missing_status=3, known_passed=False)
    assert world.run("known", "--device", "k100air") == 3
    report = json.loads((world.out / "report.json").read_text(encoding="utf-8"))
    assert report["stopped"] == "resource 002E: an open was answered with status 3 twice"
    assert opened_numbers(world.device) == [0x22, 0x01, 0x2E, 0x2E]
    opens = [i for i, p in enumerate(world.device.writes) if p[1:3] == bytes([0x08, OPEN])]
    after = world.device.writes[opens[-1] + 1:]
    leave = [wb.close_handle(0, handle) for handle in (0, 1, 2)]
    leave += [wb.write_property(0, wb.PROP_MODE, wb.MODE_HARDWARE), wb.read_property(0, wb.PROP_MODE)]
    assert after == [bytes([0x00] + payload).ljust(1025, b"\x00") for payload in leave]


def test_the_controls_are_for_the_mouse_only_and_pass_the_guard():
    assert cli.CONTROL_RESOURCES == {
        ("ironclaw", "known"): 0x01,
        ("ironclaw", "probe1"): 0x02,
        ("ironclaw", "probe2"): 0x02,
        ("ironclaw", "read"): 0x02,
    }
    for (device, _stage), number in cli.CONTROL_RESOURCES.items():
        assert device == "ironclaw"
        guard.check(wb.open_resource(0, 1, number))
        assert number not in NEVER_OPEN


# The summary, and when Ctrl+C is handed back

def test_a_failing_summary_keeps_the_exit_code(tmp_path, monkeypatch, capsys):
    world = World(tmp_path)

    def broken_summary(*args, **kwargs):
        raise RuntimeError("defect")

    monkeypatch.setattr(cli.report, "summary", broken_summary)
    assert world.run("known", "--device", "ironclaw") == 0
    assert "the summary could not be shown: RuntimeError" in capsys.readouterr().err
    assert world.device.closed and world.mutex_released == 1 and world.ctrl_c_restored == 1
    assert (world.out / "report.json").exists()


def test_ctrl_c_is_restored_only_after_the_report_and_the_summary(tmp_path, monkeypatch):
    world = World(tmp_path)
    seen = {}
    real_write, real_summary = cli.report.write, cli.report.summary

    def write(*args, **kwargs):
        seen["write"] = world.ctrl_c_restored
        return real_write(*args, **kwargs)

    def summary(*args, **kwargs):
        seen["summary"] = world.ctrl_c_restored
        return real_summary(*args, **kwargs)

    monkeypatch.setattr(cli.report, "write", write)
    monkeypatch.setattr(cli.report, "summary", summary)
    assert world.run("known", "--device", "ironclaw") == 0
    assert seen == {"write": 0, "summary": 0}
    assert world.ctrl_c_restored == 1


def test_an_unreadable_mode_at_the_start_exits_3(tmp_path):
    world = World(tmp_path)
    world.device.drop_reply(GET)
    assert world.run("known", "--device", "ironclaw") == 3
    assert len(world.device.writes) == 1
    assert world.device.writes[0][1:5] == bytes(wb.read_property(0, wb.PROP_MODE))
    report = json.loads((world.out / "report.json").read_text(encoding="utf-8"))
    assert report["stopped"] == "the mode could not be read; nothing else was sent"
    assert report["mode_after"] is None and report["leave_unanswered"] is None


# Ctrl+C asks the stage to stop

def test_ctrl_c_mid_stage_stops_restores_and_writes_the_report(tmp_path, capsys):
    world = World(tmp_path)
    real_write = world.device.write
    opens = []

    def write(packet):
        if packet[2] == OPEN:
            opens.append(packet)
            if len(opens) == 3:
                world.ctrl_c()
        return real_write(packet)

    world.device.write = write
    assert world.run("probe1", "--device", "ironclaw") == 3
    report = json.loads((world.out / "report.json").read_text(encoding="utf-8"))
    assert report["stopped"] == "interrupted" and report["mode_after"] == wb.MODE_HARDWARE
    assert len(opens) == 3
    assert world.device.mode == wb.MODE_HARDWARE and world.device.closed
    assert world.mutex_released == 1 and world.ctrl_c_restored == 1
    assert "interrupted" in capsys.readouterr().out


def test_ctrl_c_after_the_stage_does_not_lose_the_report(tmp_path, monkeypatch):
    world = World(tmp_path)
    real_write = cli.report.write

    def write_after_ctrl_c(*args, **kwargs):
        world.ctrl_c()
        return real_write(*args, **kwargs)

    monkeypatch.setattr(cli.report, "write", write_after_ctrl_c)
    assert world.run("known", "--device", "ironclaw") == 0
    assert (world.out / "report.json").exists()


def test_the_ctrl_c_handler_is_installed_before_the_device_is_opened(tmp_path):
    world = World(tmp_path)
    order = []
    world.deps.on_ctrl_c = lambda set_flag: (order.append("handler"), lambda: order.append("restored"))[1]
    real_open = world.deps.open_path
    world.deps.open_path = lambda path: (order.append("open"), real_open(path))[1]
    world.run("props", "--device", "ironclaw")
    assert order == ["handler", "open", "restored"]


def test_the_device_is_closed_when_something_fails_before_the_stage(tmp_path, monkeypatch, capsys):
    world = World(tmp_path)

    def broken_session(*args, **kwargs):
        raise TypeError("defect")

    monkeypatch.setattr(cli, "Session", broken_session)
    assert world.run("known", "--device", "ironclaw") == 2
    assert world.device.closed and world.device.writes == []
    assert world.mutex_released == 1 and world.ctrl_c_restored == 1
    assert "internal error: TypeError" in capsys.readouterr().err


def test_the_real_ctrl_c_hook_only_sets_a_flag_and_restores(monkeypatch):
    installed = []
    monkeypatch.setattr(cli.signal, "getsignal", lambda signum: "previous")
    monkeypatch.setattr(cli.signal, "signal", lambda signum, handler: installed.append((signum, handler)))
    flag = []
    restore = cli.on_ctrl_c(lambda: flag.append(True))
    signum, handler = installed[0]
    assert signum == cli.signal.SIGINT
    handler(signum, None)
    assert flag == [True]
    restore()
    assert installed[-1] == (cli.signal.SIGINT, "previous")


def test_the_real_ctrl_c_hook_restores_the_default_when_there_was_none(monkeypatch):
    installed = []
    monkeypatch.setattr(cli.signal, "getsignal", lambda signum: None)
    monkeypatch.setattr(cli.signal, "signal", lambda signum, handler: installed.append(handler))
    cli.on_ctrl_c(lambda: None)()
    assert installed[-1] is cli.signal.default_int_handler


# known first

@pytest.mark.parametrize("stage, extra", [("probe1", []), ("probe2", []), ("read", ["--ids", "01"])])
def test_refused_without_a_passed_known_report(tmp_path, capsys, stage, extra):
    world = World(tmp_path, known_passed=False)
    assert_refused(world, world.run(stage, "--device", "ironclaw", *extra))
    assert "run the known stage for this device first; it has to pass" in capsys.readouterr().err


@pytest.mark.parametrize("stage, device, passed", [("known", "ironclaw", False), ("known", "k100air", True),
                                                   ("probe1", "ironclaw", True)])
def test_refused_when_the_only_report_does_not_count(tmp_path, stage, device, passed):
    world = World(tmp_path, known_passed=False)
    World.add_report(tmp_path / "other", stage, device, passed)
    (tmp_path / "loose").mkdir()
    (tmp_path / "loose" / "res-0022.bin").write_bytes(b"\x00")
    assert_refused(world, world.run("probe1", "--device", "ironclaw"))


def test_allowed_with_a_passed_known_report_for_the_device(tmp_path):
    world = World(tmp_path, known_passed=False)
    World.add_report(tmp_path / "failed", "known", "ironclaw", False)
    World.add_report(tmp_path / "passed", "known", "ironclaw", True)
    (tmp_path / "broken").mkdir()
    (tmp_path / "broken" / "report.json").write_text("{not json", encoding="utf-8")
    assert world.run("probe1", "--device", "ironclaw") == 0


def test_known_and_props_need_no_earlier_report(tmp_path):
    world = World(tmp_path, known_passed=False)
    assert world.run("props", "--device", "ironclaw") == 0
    world = World(tmp_path / "k", known_passed=False)
    assert world.run("known", "--device", "ironclaw") == 0


def test_the_known_check_reads_no_bin_file(tmp_path, monkeypatch):
    world = World(tmp_path)
    (tmp_path / "earlier-known" / "res-0022.bin").write_bytes(b"\x01")
    real_open = Path.open
    real_read_bytes = Path.read_bytes

    def no_bin(path, *args, **kwargs):
        assert path.suffix != ".bin", path
        return real_open(path, *args, **kwargs)

    def no_bin_bytes(path):
        assert path.suffix != ".bin", path
        return real_read_bytes(path)

    monkeypatch.setattr(Path, "open", no_bin)
    monkeypatch.setattr(Path, "read_bytes", no_bin_bytes)
    assert world.run("probe1", "--device", "ironclaw") == 0


def gate_world(tmp_path, **fields):
    world = World(tmp_path, known_passed=False)
    World.add_full_report(tmp_path / "earlier", **fields)
    return world


def test_the_gate_refuses_a_passed_known_run_that_stopped(tmp_path, capsys):
    world = gate_world(tmp_path, stage="known", device="ironclaw", passed=True, stopped="interrupted",
                       mode_after=1)
    assert_refused(world, world.run("probe1", "--device", "ironclaw"))
    assert ("run the known stage for this device first; it has to pass, without a stop, "
            "and leave the device in hardware mode") in capsys.readouterr().err


@pytest.mark.parametrize("mode_after", [2, None])
def test_the_gate_refuses_a_passed_known_run_not_back_in_hardware_mode(tmp_path, mode_after):
    world = gate_world(tmp_path, stage="known", device="ironclaw", passed=True, stopped=None,
                       mode_after=mode_after)
    assert_refused(world, world.run("probe1", "--device", "ironclaw"))


@pytest.mark.parametrize("missing", ["stopped", "mode_after"])
def test_the_gate_refuses_a_report_without_the_new_keys(tmp_path, missing):
    fields = {"stage": "known", "device": "ironclaw", "passed": True, "stopped": None, "mode_after": 1}
    del fields[missing]
    world = gate_world(tmp_path, **fields)
    assert_refused(world, world.run("probe1", "--device", "ironclaw"))


def test_the_gate_accepts_a_full_passed_report(tmp_path):
    world = gate_world(tmp_path, stage="known", device="ironclaw", passed=True, stopped=None, mode_after=1)
    assert world.run("probe1", "--device", "ironclaw") == 0


# The mutex, with a name of its own (never the tray app's)

@pytest.mark.skipif(sys.platform != "win32", reason="Windows mutex")
def test_the_mutex_can_be_taken_once_and_again_after_release():
    release = cli.take_mutex()
    assert release is not None
    try:
        assert cli.take_mutex() is None                     # already exists
    finally:
        release()
    again = cli.take_mutex()
    assert again is not None
    again()


def test_tools_take_this_apps_name_and_release_it():
    release = cli.take_mutex()
    assert release is not None
    try:
        assert instance.create_mutex(names.INSTANCE_MUTEX) == (instance.EXISTS, None)
    finally:
        release()
    kind, handle = instance.create_mutex(names.INSTANCE_MUTEX)
    assert kind == instance.MADE
    instance.close(handle)


def test_the_mutex_refuses_when_the_descriptor_cannot_be_built(monkeypatch):
    monkeypatch.setattr(instance, "_SDDL", "this is not SDDL")
    with pytest.raises(cli.Refusal, match="single-instance mutex could not be created"):
        cli.take_mutex()


def test_no_logging_is_configured(tmp_path):
    root = logging.getLogger()
    before = (list(root.handlers), root.level)
    world = World(tmp_path)
    world.run("known", "--device", "ironclaw")
    assert (list(root.handlers), root.level) == before


def test_help_describes_every_stage_and_says_it_only_reads(capsys):
    assert cli.main(["--help"], deps=cli.Deps()) == 0
    out = capsys.readouterr().out
    assert "only reads" in out
    for stage in ("props", "known", "probe1", "probe2", "read"):
        assert sum(line.strip().startswith(stage) for line in out.splitlines()) >= 1


def test_the_default_folder_is_under_local_app_data(monkeypatch, tmp_path):
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    folder = cli.default_out("k100air", "probe1")
    assert folder.parent == tmp_path / "LeanRGBControl" / "onboard"
    name = folder.name
    assert name.startswith("k100air-") and name.endswith("-probe1")
    date, time_ = name.split("-")[1:3]
    assert len(date) == 8 and date.isdigit() and len(time_) == 6 and time_.isdigit()


def _imports(path: Path) -> set[str]:
    names = set()
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if isinstance(node, ast.Import):
            names.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            names.add(node.module)
            names.update(f"{node.module}.{alias.name}" for alias in node.names)
    return names


def test_the_tool_does_not_import_the_tray_app():
    package = Path(cli.__file__).resolve().parent.parent
    seen, todo = set(), ["leanrgbcontrol.onboard.__main__"]
    while todo:
        name = todo.pop()
        if name in seen:
            continue
        seen.add(name)
        relative = Path(*name.split("."))
        for candidate in (package.parent / relative.with_suffix(".py"), package.parent / relative / "__init__.py"):
            if candidate.exists():
                todo.extend(n for n in _imports(candidate) if n.startswith("leanrgbcontrol"))
                seen.update(n for n in _imports(candidate) if not n.startswith("leanrgbcontrol"))
                break
    assert {"leanrgbcontrol.onboard.stages", "leanrgbcontrol.onboard.session", "leanrgbcontrol.onboard.guard"} <= seen
    for forbidden in ("tkinter", "pystray", "leanrgbcontrol.engine", "leanrgbcontrol.ui", "leanrgbcontrol.winutil"):
        assert not any(n == forbidden or n.startswith(forbidden + ".") for n in seen), forbidden
