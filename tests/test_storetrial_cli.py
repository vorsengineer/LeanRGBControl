"""The store trial's command line: start-up checks, exit codes and the saved reports."""
import ast
import hashlib
import json
from pathlib import Path

import pytest

from leanrgbcontrol import catalog
from leanrgbcontrol import wire_bragi as wb
from leanrgbcontrol.onboard.session import ResourceInfo
from leanrgbcontrol.storetrial import __main__ as cli
from leanrgbcontrol.storetrial import report, steps
from leanrgbcontrol.storetrial.images import FACTORY_IMAGE, FILE_EFFECT, FILE_LAYERS, LAYER_LIST, static_image
from tests.onboard_fake import GET, SET, FakeClock
from tests.storetrial_fake import WRITE, TrialDevice

RED = static_image((0xFF, 0x00, 0x00))
UNKNOWN = bytes(136)


class World:
    """Everything outside the tool, replaced: the HID bus with one model keyboard, the mutex, the clock."""

    def __init__(self, tmp_path, *, effect=FACTORY_IMAGE, lengths=(1025, 1025), matches=1, mutex_free=True):
        product = next(p for p in catalog.PRODUCTS if p.key == "k100air")
        self.pid = product.cable_ids[0]
        self.lengths = lengths
        self.clock = FakeClock()
        self.device = TrialDevice(clock=self.clock, resources={FILE_LAYERS: LAYER_LIST, FILE_EFFECT: effect})
        self.matches = matches
        self.mutex_free = mutex_free
        self.mutex_taken = 0
        self.mutex_released = 0
        self.opened = []
        self.out = tmp_path / "out"
        self.set_flag = None
        self.ctrl_c_installed = 0
        self.ctrl_c_restored = 0
        self.deps = cli.Deps(
            find=self.find, report_lengths=self.report_lengths, open_path=self.open_path,
            take_mutex=self.take_mutex, default_out=lambda device, stage: self.out,
            clock=self.clock, sleep=self.clock.advance, on_ctrl_c=self.on_ctrl_c,
        )

    def on_ctrl_c(self, set_flag):
        self.set_flag = set_flag
        self.ctrl_c_installed += 1

        def restore():
            self.ctrl_c_restored += 1
        return restore

    def find(self, vid, pid, *, interface=None, usage_page=None, usage=None):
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

    def report(self) -> dict:
        return json.loads((self.out / "report.json").read_text(encoding="utf-8"))

    def drop_the_last_mode_read(self):
        """The mode read after the set to hardware mode in the leave sequence gets no reply."""
        real_write = self.device.write

        def write(packet):
            written = real_write(packet)
            if packet[2] == SET and packet[5] == wb.MODE_HARDWARE:
                self.device.drop_reply(GET)
            return written

        self.device.write = write


def writes(world):
    return [packet[2] for packet in world.device.writes].count(WRITE)


def assert_refused(world, code):
    assert code == 2
    assert world.device.writes == []
    assert world.opened == []


# Refusals before anything is sent

def test_refused_while_the_tray_app_holds_the_mutex(tmp_path, capsys):
    world = World(tmp_path, mutex_free=False)
    assert_refused(world, world.run("check"))
    assert "the tray app is running; quit it first" in capsys.readouterr().err


def test_refused_when_the_device_is_not_found(tmp_path, capsys):
    world = World(tmp_path, matches=0)
    assert_refused(world, world.run("check"))
    assert "not connected by cable" in capsys.readouterr().err


def test_refused_when_the_device_is_found_twice(tmp_path, capsys):
    world = World(tmp_path, matches=2)
    assert_refused(world, world.run("store", "--colour", "FF0000"))
    assert "found more than once" in capsys.readouterr().err


@pytest.mark.parametrize("command", [["check"], ["store", "--colour", "FF0000"], ["restore"]])
@pytest.mark.parametrize("lengths", [(65, 65), (1025, 65), (65, 1025), (0, 0)])
def test_refused_when_the_lengths_are_not_1025(tmp_path, capsys, command, lengths):
    world = World(tmp_path, lengths=lengths)
    assert_refused(world, world.run(*command))
    assert "1025" in capsys.readouterr().err


def test_refused_when_the_output_folder_is_inside_a_git_repository(tmp_path, capsys):
    repo = tmp_path / "repo"
    (repo / ".git").mkdir(parents=True)
    world = World(tmp_path)
    assert_refused(world, world.run("check", "--out", str(repo / "sub" / "trial")))
    assert "git" in capsys.readouterr().err
    assert not (repo / "sub").exists()


def test_refused_when_the_output_folder_already_holds_files(tmp_path):
    world = World(tmp_path)
    world.out.mkdir()
    (world.out / "report.txt").write_text("earlier run\n", encoding="utf-8")
    assert_refused(world, world.run("store", "--colour", "FF0000"))
    assert (world.out / "report.txt").read_text(encoding="utf-8") == "earlier run\n"


@pytest.mark.parametrize("argv", [
    ["store"],
    ["store", "--colour", "#FF0000"],
    ["store", "--colour", "FF00"],
    ["store", "--colour", "GG0000"],
    ["store", "--colour", "FF00000"],
    ["check", "--colour", "FF0000"],
    ["restore", "--colour", "FF0000"],
    ["store", "--colour", "FF0000", "--accept-length", "136"],
    ["check", "--accept-length", "136"],
    ["restore", "--accept-length", "0"],
    ["restore", "--accept-length", "4097"],
    ["restore", "--accept-length", "0x88"],
    ["restore", "--accept-length", "+136"],
    ["write"],
    [],
])
def test_refused_arguments(tmp_path, argv):
    world = World(tmp_path)
    assert_refused(world, world.run(*argv))
    assert world.mutex_taken == 0


def test_nothing_is_created_when_a_check_fails(tmp_path):
    world = World(tmp_path, matches=0)
    world.run("store", "--colour", "FF0000")
    assert not world.out.exists()


# Runs and their reports

def test_the_report_names_the_tool(tmp_path):
    world = World(tmp_path, effect=FACTORY_IMAGE)
    world.run("check")
    assert world.report()["tool"] == "leanrgbcontrol.storetrial"


def test_check_run(tmp_path, capsys):
    world = World(tmp_path)
    assert world.run("check") == 0
    names = sorted(p.name for p in world.out.iterdir())
    assert names == ["report.json", "report.txt", "res-6D61.bin", "res-6D62.bin"]
    assert (world.out / "res-6D61.bin").read_bytes() == LAYER_LIST
    assert (world.out / "res-6D62.bin").read_bytes() == FACTORY_IMAGE
    data = world.report()
    assert data["command"] == "check" and data["colour"] is None
    assert data["before"]["kind"] == "factory"
    assert data["layers"]["kind"] == "expected"
    assert data["before"]["sha256"] == hashlib.sha256(FACTORY_IMAGE).hexdigest()
    assert data["before"]["copies_equal"] is True
    assert data["firmware"] == "5.13.81"
    assert data["product_id"] == "1BAB" and data["lengths"] == [1025, 1025]
    assert data["write_handed"] is False and data["outcome"] is None and data["sent_sha256"] is None
    assert writes(world) == 0
    out = capsys.readouterr().out
    assert str(world.out) in out and "factory" in out
    assert "Nothing was written to the keyboard's memory" in out
    assert "30 seconds" not in out
    assert world.device.closed


def test_store_run(tmp_path, capsys):
    world = World(tmp_path)
    assert world.run("store", "--colour", "ff0000") == 0
    assert (world.out / report.BEFORE_NAME).read_bytes() == FACTORY_IMAGE
    assert (world.out / report.AFTER_NAME).read_bytes() == RED
    assert world.device.resources[FILE_EFFECT] == RED
    data = world.report()
    assert data["outcome"] == "stored and verified"
    assert data["colour"] == "FF0000"
    assert data["write_handed"] is True and data["write_status"] == 0
    assert data["before"]["kind"] == "factory" and data["after"]["kind"] == "static FF0000"
    assert data["sent_sha256"] == hashlib.sha256(RED).hexdigest()
    assert writes(world) == 1
    out = capsys.readouterr().out
    assert "stored and verified" in out and "status 0" in out
    assert "Wait at least 30 seconds before unplugging the keyboard or switching it off." in out
    assert "30 seconds" in (world.out / "report.txt").read_text(encoding="utf-8")


def test_restore_run(tmp_path):
    world = World(tmp_path, effect=RED)
    assert world.run("restore") == 0
    assert world.device.resources[FILE_EFFECT] == FACTORY_IMAGE
    assert (world.out / report.BEFORE_NAME).read_bytes() == RED
    assert (world.out / report.AFTER_NAME).read_bytes() == FACTORY_IMAGE
    assert world.report()["outcome"] == "stored and verified"


def test_restore_with_accept_length_reaches_the_write(tmp_path):
    world = World(tmp_path, effect=RED + bytes(4))
    assert world.run("restore") == 3
    assert writes(world) == 0
    assert "--accept-length 140" in world.report()["stopped"]
    world = World(tmp_path / "again", effect=RED + bytes(4))
    assert world.run("restore", "--accept-length", "140") == 0
    assert writes(world) == 1
    assert world.device.resources[FILE_EFFECT] == FACTORY_IMAGE


@pytest.mark.parametrize("command, image", [
    (["check"], None), (["store", "--colour", "FF0000"], RED), (["restore"], FACTORY_IMAGE),
])
def test_the_link_gets_the_runs_image_and_the_lengths(tmp_path, monkeypatch, command, image):
    seen = []
    real = cli.TrialLink

    def spy(device, *, in_len, out_len, image):
        seen.append((in_len, out_len, image))
        return real(device, in_len=in_len, out_len=out_len, image=image)

    monkeypatch.setattr(cli, "TrialLink", spy)
    world = World(tmp_path, effect=RED if command == ["restore"] else FACTORY_IMAGE)
    world.run(*command)
    assert seen == [(1025, 1025, image)]


def refused_write(world):
    world.device.answer_status(WRITE, 3)


def garbled(world):
    world.device.write_effect = "garble"


def wrong_firmware(world):
    world.device.firmware = bytes.fromhex("050D5200")


def unknown_content(world):
    world.device.resources[FILE_EFFECT] = UNKNOWN


def already_equal(world):
    world.device.resources[FILE_EFFECT] = RED


def mode_not_confirmed(world):
    world.drop_the_last_mode_read()


def refused_and_mode_not_confirmed(world):
    refused_write(world)
    world.drop_the_last_mode_read()


@pytest.mark.parametrize("name, command, setup, code", [
    ("refused write", "store", refused_write, 5),
    ("garbled", "store", garbled, 5),
    ("wrong firmware", "store", wrong_firmware, 3),
    ("unknown content", "store", unknown_content, 3),
    ("already equal", "store", already_equal, 0),
    ("no write, mode not confirmed", "check", mode_not_confirmed, 4),
    ("store, nothing to write, mode not confirmed", "store",lambda w: (already_equal(w), mode_not_confirmed(w)), 4),
    ("refused write and mode not confirmed", "store", refused_and_mode_not_confirmed, 5),
])
def test_exit_codes(tmp_path, capsys, name, command, setup, code):
    world = World(tmp_path)
    setup(world)
    argv = ["store", "--colour", "FF0000"] if command == "store" else [command]
    assert world.run(*argv) == code
    data = world.report()
    out = capsys.readouterr().out
    if data["write_handed"]:
        assert "Wait at least 30 seconds" in out
        assert data["outcome"] in out
    else:
        assert "Nothing was written to the keyboard's memory" in out
        assert "30 seconds" not in out
    if name.endswith("mode not confirmed"):
        assert data["mode_after"] is None
        assert "hardware mode could not be confirmed" in out.lower()


def test_a_refused_write_is_named_with_its_status(tmp_path, capsys):
    world = World(tmp_path)
    refused_write(world)
    assert world.run("store", "--colour", "FF0000") == 5
    out = capsys.readouterr().out
    assert "refused, nothing changed" in out and "status 3" in out
    assert "stored and verified" not in out
    assert world.report()["write_status"] == 3


def test_a_run_stopped_before_the_write_says_nothing_was_written(tmp_path, capsys):
    world = World(tmp_path, effect=UNKNOWN)
    assert world.run("store", "--colour", "FF0000") == 3
    out = capsys.readouterr().out
    assert "unknown content" in out
    assert "Nothing was written to the keyboard's memory" in out
    assert writes(world) == 0
    assert not (world.out / report.AFTER_NAME).exists()


def test_a_write_without_a_read_back_says_not_verified(tmp_path, capsys):
    world = World(tmp_path)
    world.device.drop_reply(WRITE)
    for _ in range(steps.PINGS_AFTER_SILENT_WRITE):
        world.device.drop_reply(wb.CMD_PING)
    assert world.run("store", "--colour", "FF0000") == 5
    out = capsys.readouterr().out
    assert "not verified: run check" in out and "no reply" in out
    assert "Wait at least 30 seconds" in out
    assert world.report()["write_status"] is None


def test_report_json_holds_no_contents_and_not_the_sent_bytes(tmp_path):
    runs = [("check", FACTORY_IMAGE, []), ("store", FACTORY_IMAGE, ["--colour", "FF0000"]),
            ("restore", RED, [])]
    for command, effect, extra in runs:
        world = World(tmp_path / command, effect=effect)
        world.run(command, *extra)
        for name in ("report.json", "report.txt"):
            text = (world.out / name).read_text(encoding="utf-8").lower()
            for image in (FACTORY_IMAGE, RED):
                for start in range(len(image) - 7):
                    window = image[start:start + 8]
                    for form in (window.hex(), window.hex(" ")):
                        assert form not in text, (command, name, start)
        data = world.report()
        replies = [data["firmware_reply"], data["write_length_reply"]]
        for part in ("layers", "before", "after"):
            if data[part] is not None:
                replies += [copy["length_reply"] for copy in data[part]["copies"] if copy is not None]
        replies = [reply for reply in replies if reply is not None]
        assert replies
        for reply in replies:
            assert len(reply) <= 18 and int(reply, 16) >= 0


def test_save_before_reads_back_what_it_wrote(tmp_path, monkeypatch):
    report.save_before(tmp_path, RED)
    assert (tmp_path / report.BEFORE_NAME).read_bytes() == RED
    other = tmp_path / "other"
    other.mkdir()
    monkeypatch.setattr(Path, "read_bytes", lambda self: b"other")
    with pytest.raises(OSError):
        report.save_before(other, RED)


def test_a_failed_save_before_writes_nothing(tmp_path, monkeypatch):
    def broken(folder, data):
        raise OSError("disk full")

    monkeypatch.setattr(cli.report, "save_before", broken)
    world = World(tmp_path)
    assert world.run("store", "--colour", "FF0000") == 3
    assert writes(world) == 0
    assert "could not be saved" in world.report()["stopped"]


def broken_report_write(*args, **kwargs):
    raise RuntimeError("disk full at C:\\private\\path")


def test_a_failed_report_write_still_gives_the_summary(tmp_path, monkeypatch, capsys):
    world = World(tmp_path)
    monkeypatch.setattr(cli.report, "write", broken_report_write)
    assert world.run("check") == 3
    out, err = capsys.readouterr()
    assert "the report could not be written: RuntimeError" in err
    assert "private" not in out + err
    assert "Saved in" not in out
    assert "The report could not be written" in out and str(world.out) in out
    assert "Nothing was written to the keyboard's memory" in out
    assert world.mutex_released == 1 and world.device.closed and world.ctrl_c_restored == 1


def test_a_failed_report_write_after_a_verified_store_exits_5(tmp_path, monkeypatch, capsys):
    world = World(tmp_path)
    monkeypatch.setattr(cli.report, "write", broken_report_write)
    assert world.run("store", "--colour", "FF0000") == 5
    assert world.device.resources[FILE_EFFECT] == RED and writes(world) == 1
    out, err = capsys.readouterr()
    assert "the report could not be written: RuntimeError" in err
    assert "Saved in" not in out
    assert "The report could not be written" in out
    assert "stored and verified" in out and "status 0" in out
    assert "Wait at least 30 seconds before unplugging the keyboard or switching it off." in out
    assert world.mutex_released == 1 and world.device.closed and world.ctrl_c_restored == 1


def test_a_failed_report_write_keeps_exit_5(tmp_path, monkeypatch):
    world = World(tmp_path)
    refused_write(world)
    monkeypatch.setattr(cli.report, "write", broken_report_write)
    assert world.run("store", "--colour", "FF0000") == 5


# What the console says during and after a write

HANDED_LINE = ("Write sent. Do not unplug or switch off the keyboard until this run has ended "
               "(it can take up to about a minute).")


@pytest.mark.parametrize("argv, effect", [(["store", "--colour", "FF0000"], FACTORY_IMAGE), (["restore"], RED)])
def test_a_write_is_announced_as_soon_as_it_is_sent(tmp_path, capsys, argv, effect):
    world = World(tmp_path, effect=effect)
    seen = []
    real_write = world.device.write

    def write(packet):
        written = real_write(packet)
        if packet[2] == WRITE:
            seen.append(capsys.readouterr().out)          # what was printed until the write packet
        return written

    world.device.write = write
    assert world.run(*argv) == 0
    out = seen[0] + capsys.readouterr().out
    assert HANDED_LINE not in seen[0]
    assert out.count(HANDED_LINE) == 1
    start = out.splitlines()[0]
    assert "up to about a minute" in start and "connected until the summary appears" in start
    assert out.index(HANDED_LINE) < out.index("Saved in")


def test_check_does_not_announce_a_write(tmp_path, capsys):
    world = World(tmp_path)
    assert world.run("check") == 0
    assert HANDED_LINE not in capsys.readouterr().out


def test_a_store_stopped_before_the_write_does_not_announce_one(tmp_path, capsys):
    world = World(tmp_path, effect=UNKNOWN)
    assert world.run("store", "--colour", "FF0000") == 3
    out = capsys.readouterr().out
    assert HANDED_LINE not in out
    assert "Write sent" not in out


def test_a_failed_hid_write_is_announced_too(tmp_path, capsys):
    world = World(tmp_path)
    world.device.fail_write(WRITE)
    assert world.run("store", "--colour", "FF0000") == 5
    assert capsys.readouterr().out.count(HANDED_LINE) == 1


def handed_result(outcome, *, stopped=None, mode_after=wb.MODE_HARDWARE, status=0):
    return steps.TrialResult("store", colour=(0xFF, 0, 0), sent=RED, write_handed=True, write_status=status,
                             outcome=outcome, stopped=stopped, leave_unanswered=0, mode_after=mode_after,
                             mode_before=wb.MODE_HARDWARE, firmware_reply=bytes.fromhex("000200050D5100"))


def test_a_handed_write_never_exits_3():
    assert cli.exit_code(handed_result(steps.STORED, stopped="x")) == 0
    assert cli.exit_code(handed_result(steps.REFUSED, stopped="x", status=3)) == 5
    assert cli.exit_code(handed_result(steps.STORED, stopped="x", mode_after=None)) == 4
    assert cli.exit_code(handed_result(steps.NOT_VERIFIED, stopped="x", mode_after=None)) == 5


def test_exit_codes_without_a_handed_write():
    result = steps.TrialResult("store", stopped="x", leave_unanswered=0, mode_after=wb.MODE_HARDWARE)
    assert cli.exit_code(result) == 3
    result.mode_after = None
    assert cli.exit_code(result) == 4
    assert cli.exit_code(steps.TrialResult("check", leave_unanswered=0, mode_after=wb.MODE_HARDWARE)) == 0


NEXT_STEPS = [
    (steps.STORED_UNCONFIRMED, "The file holds what was sent, but the write was not confirmed (exit 5). "
                               "Run check before going on."),
    (steps.REFUSED, "The keyboard refused the write; the file is as it was (exit 5)."),
    (steps.NOT_STORED, "The write changed nothing; the file is as it was (exit 5)."),
    (steps.CHANGED, "The file now holds something else than was sent (exit 5). Do not switch the keyboard off; "
                    "decide about restore."),
    (steps.NOT_VERIFIED, "What the file holds now is not known (exit 5). Run check."),
]


@pytest.mark.parametrize("outcome, line", NEXT_STEPS)
def test_the_summary_ends_with_what_to_do_next(tmp_path, outcome, line):
    text = report.summary(handed_result(outcome), tmp_path)
    lines = text.splitlines()
    assert lines[-1] == line
    assert any(entry.startswith("Outcome:") and outcome in entry for entry in lines)
    for _, other in NEXT_STEPS:
        if other != line:
            assert other not in text


def test_a_verified_store_has_no_next_step_line(tmp_path):
    text = report.summary(handed_result(steps.STORED), tmp_path)
    for _, line in NEXT_STEPS:
        assert line not in text


def test_a_run_stopped_at_the_firmware_check_says_the_mode_was_not_read(tmp_path, capsys):
    world = World(tmp_path)
    wrong_firmware(world)
    assert world.run("store", "--colour", "FF0000") == 3
    out = capsys.readouterr().out
    assert "Mode before not read, after not read" in out
    assert "unreadable" not in out
    text = (world.out / "report.txt").read_text(encoding="utf-8")
    assert "Mode before:     not read" in text and "Mode after:      not read" in text
    assert "unreadable" not in text


def test_a_mode_read_without_a_usable_reply_is_unreadable(tmp_path, capsys):
    world = World(tmp_path)
    world.device.drop_reply(GET, after=1)              # the firmware read is answered, the mode read is not
    assert world.run("check") == 3
    out = capsys.readouterr().out
    assert "Mode before unreadable" in out
    assert "Mode before:     unreadable" in (world.out / "report.txt").read_text(encoding="utf-8")


def test_copies_equal_needs_two_complete_copies():
    part = ResourceInfo(FILE_EFFECT, data=RED[:100], complete=False)
    assert report._file_data(steps.FileRead(FILE_EFFECT, part, part))["copies_equal"] is False
    whole = ResourceInfo(FILE_EFFECT, data=RED, complete=True)
    assert report._file_data(steps.FileRead(FILE_EFFECT, whole, whole))["copies_equal"] is True


def test_a_read_back_stopped_after_two_equal_copies_says_why(tmp_path, capsys):
    world = World(tmp_path)
    # Closes: 3 entering, 2 in each of the 4 pre-reads, 1 before the open, 1 after the write,
    # 2 in the first read-back copy, 1 before the second copy's open; the 17th is that copy's last.
    world.device.drop_reply(wb.CMD_CLOSE_HANDLE, after=16)
    assert world.run("store", "--colour", "FF0000") == 5
    data = world.report()
    assert data["outcome"] == "not verified"
    assert data["after"]["copies_equal"] is True
    assert data["stopped"] == "read-back: file 6D62, second copy: no reply to the close"
    clause = "read-back stopped: file 6D62, second copy: no reply to the close"
    out = capsys.readouterr().out
    after_line = next(line for line in out.splitlines() if line.startswith("6D62 after:"))
    assert "both copies complete and equal" in after_line and clause in after_line
    text = (world.out / "report.txt").read_text(encoding="utf-8")
    after_line = next(line for line in text.splitlines() if line.startswith("6D62 after:"))
    assert "both copies complete and equal" in after_line and clause in after_line


def test_a_verified_store_names_no_read_back_stop(tmp_path, capsys):
    world = World(tmp_path)
    assert world.run("store", "--colour", "FF0000") == 0
    assert "read-back stopped" not in capsys.readouterr().out
    assert "read-back stopped" not in (world.out / "report.txt").read_text(encoding="utf-8")


def broken_summary(*args, **kwargs):
    raise UnicodeEncodeError("cp1252", "✓", 0, 1, "character maps to <undefined>")


@pytest.mark.parametrize("argv, setup, code, named, handed", [
    (["store", "--colour", "FF0000"], None, 0, "stored and verified", "yes"),
    (["store", "--colour", "FF0000"], refused_write, 5, "refused, nothing changed", "yes"),
    (["store", "--colour", "FF0000"], unknown_content, 3, "unknown content in 6D62: nothing written", "no"),
])
def test_a_summary_that_fails_still_gives_the_exit_code(tmp_path, monkeypatch, capsys, argv, setup, code, named,
                                                        handed):
    world = World(tmp_path)
    if setup is not None:
        setup(world)
    monkeypatch.setattr(cli.report, "summary", broken_summary)
    assert world.run(*argv) == code
    err = capsys.readouterr().err
    fallback = [line for line in err.splitlines() if "summary could not be shown" in line]
    assert len(fallback) == 1
    assert "UnicodeEncodeError" in fallback[0] and named in fallback[0]
    assert f"write packet handed to the keyboard: {handed}" in fallback[0]
    assert world.mutex_released == 1 and world.device.closed and world.ctrl_c_restored == 1


# Ctrl+C and the mutex

def test_ctrl_c_before_the_write_writes_nothing(tmp_path, capsys):
    world = World(tmp_path)
    real_write = world.device.write

    def write(packet):
        if packet[2] == wb.CMD_OPEN_ENDPOINT:
            world.set_flag()
        return real_write(packet)

    world.device.write = write
    assert world.run("store", "--colour", "FF0000") == 3
    assert writes(world) == 0
    assert world.report()["stopped"] == "interrupted"
    assert world.device.mode == wb.MODE_HARDWARE
    assert "Nothing was written to the keyboard's memory" in capsys.readouterr().out


@pytest.mark.parametrize("argv", [["check"], ["store", "--colour", "FF0000"], ["restore"]])
def test_ctrl_c_handler_is_restored(tmp_path, argv):
    world = World(tmp_path)
    world.run(*argv)
    assert world.ctrl_c_installed == 1 and world.ctrl_c_restored == 1


def test_ctrl_c_handler_is_restored_when_the_device_cannot_be_opened(tmp_path):
    world = World(tmp_path)

    def failing_open(path):
        raise OSError("open failed")

    world.deps.open_path = failing_open
    assert world.run("check") == 2
    assert world.ctrl_c_installed == 1 and world.ctrl_c_restored == 1


def test_the_ctrl_c_handler_is_installed_before_the_device_is_opened(tmp_path):
    world = World(tmp_path)
    order = []
    world.deps.on_ctrl_c = lambda set_flag: (order.append("handler"), lambda: order.append("restored"))[1]
    real_open = world.deps.open_path
    world.deps.open_path = lambda path: (order.append("open"), real_open(path))[1]
    world.run("check")
    assert order == ["handler", "open", "restored"]


def test_the_mutex_is_released_after_a_run(tmp_path):
    world = World(tmp_path)
    assert world.run("store", "--colour", "FF0000") == 0
    assert world.mutex_taken == 1 and world.mutex_released == 1


@pytest.mark.parametrize("setup", ["device missing", "lengths", "open fails"])
def test_the_mutex_is_released_after_a_refusal(tmp_path, setup):
    world = World(tmp_path, matches=0 if setup == "device missing" else 1,
                  lengths=(65, 65) if setup == "lengths" else (1025, 1025))
    if setup == "open fails":
        world.deps.open_path = lambda path: (_ for _ in ()).throw(OSError("open failed"))
    assert world.run("check") == 2
    assert world.mutex_taken == 1 and world.mutex_released == 1


def test_the_tray_app_and_the_survey_do_not_import_storetrial():
    package = Path(cli.__file__).resolve().parent.parent
    sources = sorted(package.glob("*.py")) + sorted((package / "onboard").glob("*.py"))
    assert len(sources) > 10
    for source in sources:
        for node in ast.walk(ast.parse(source.read_text(encoding="utf-8"))):
            names = []
            if isinstance(node, ast.Import):
                names = [alias.name for alias in node.names]
            elif isinstance(node, ast.ImportFrom):
                module = node.module or ""
                names = [module] + [f"{module}.{alias.name}" for alias in node.names]
                names += [alias.name for alias in node.names if node.level]
            for name in names:
                assert "storetrial" not in name.split("."), (source.name, name)
