"""The check for other RGB programs. The real process list is never read: every test injects it."""
import ctypes

import pytest

from leanrgbcontrol import winutil

INVALID = ctypes.c_void_p(-1).value
SNAPSHOT = 0x2A4


def test_rgb_programs_are_lower_case_executable_names():
    assert winutil.RGB_PROGRAMS == frozenset({"signalrgb.exe", "icue.exe", "openrgb.exe", "armourycrate.exe"})
    assert all(name == name.lower() and name.endswith(".exe") and " " not in name
               for name in winutil.RGB_PROGRAMS)


def test_other_rgb_programs():
    assert winutil.other_rgb_programs(running={"icue.exe", "explorer.exe"}) == ["icue.exe"]
    assert winutil.other_rgb_programs(running={"iCUE.EXE", "Explorer.exe"}) == ["icue.exe"]
    assert winutil.other_rgb_programs(running={"OpenRGB.exe", "ArmouryCrate.exe", "SignalRgb.EXE", "icue.exe"}) == [
        "armourycrate.exe", "icue.exe", "openrgb.exe", "signalrgb.exe"]
    assert winutil.other_rgb_programs(running=set()) == []
    assert winutil.other_rgb_programs(running={"icue", "icue.exe.bak", "notepad.exe"}) == []


def test_other_rgb_programs_reads_the_process_list_when_not_given(monkeypatch):
    monkeypatch.setattr(winutil, "running_programs", lambda: {"openrgb.exe", "python.exe"})

    assert winutil.other_rgb_programs() == ["openrgb.exe"]


def test_other_rgb_programs_passes_on_a_list_that_cannot_be_read(monkeypatch):
    def unreadable():
        raise OSError("no list")

    monkeypatch.setattr(winutil, "running_programs", unreadable)

    with pytest.raises(OSError):
        winutil.other_rgb_programs()


class FakeKernel:
    """Stands in for the three process-list calls and CloseHandle; hands out `names` one per entry."""

    def __init__(self, names, *, snapshot=SNAPSHOT, first_fails=False, end_error=winutil.ERROR_NO_MORE_FILES):
        self.names = list(names)
        self.snapshot = snapshot
        self.first_fails = first_fails
        self.end_error = end_error
        self.closed = []
        self.sizes = []

    def install(self, monkeypatch):
        monkeypatch.setattr(winutil._k32, "CreateToolhelp32Snapshot", self.create)
        monkeypatch.setattr(winutil._k32, "Process32FirstW", self.first)
        monkeypatch.setattr(winutil._k32, "Process32NextW", self.next)
        monkeypatch.setattr(winutil._k32, "CloseHandle", self.close)

    def create(self, flags, pid):
        assert (flags, pid) == (winutil.TH32CS_SNAPPROCESS, 0)
        return self.snapshot

    def _fill(self, handle, entry):
        assert handle.value == self.snapshot
        entry = entry._obj
        self.sizes.append(entry.dwSize)
        if not self.names:
            ctypes.set_last_error(self.end_error)
            return False
        ctypes.set_last_error(0)
        entry.szExeFile = self.names.pop(0)
        return True

    def first(self, handle, entry):
        if self.first_fails:
            return False
        return self._fill(handle, entry)

    def next(self, handle, entry):
        return self._fill(handle, entry)

    def close(self, handle):
        self.closed.append(handle.value)
        return True


def test_running_programs_lists_every_process_in_lower_case(monkeypatch):
    kernel = FakeKernel(["System", "iCUE.exe", "explorer.exe", "EXPLORER.EXE"])
    kernel.install(monkeypatch)

    assert winutil.running_programs() == {"system", "icue.exe", "explorer.exe"}
    assert kernel.closed == [SNAPSHOT]
    assert set(kernel.sizes) == {ctypes.sizeof(winutil.PROCESSENTRY32W)}


def test_running_programs_raises_when_the_list_breaks_off(monkeypatch):
    kernel = FakeKernel(["System", "explorer.exe"], end_error=5)
    kernel.install(monkeypatch)

    with pytest.raises(OSError):
        winutil.running_programs()

    assert kernel.closed == [SNAPSHOT]


def test_running_programs_raises_when_the_snapshot_fails(monkeypatch):
    kernel = FakeKernel(["icue.exe"], snapshot=INVALID)
    kernel.install(monkeypatch)

    with pytest.raises(OSError):
        winutil.running_programs()

    assert kernel.closed == []


def test_a_null_snapshot_raises_and_closes_nothing(monkeypatch):
    kernel = FakeKernel(["icue.exe"], snapshot=None)
    kernel.install(monkeypatch)

    with pytest.raises(OSError):
        winutil.running_programs()
    with pytest.raises(OSError):
        winutil.other_rgb_programs()

    assert kernel.closed == []
    assert kernel.sizes == []


def test_running_programs_raises_when_the_first_entry_cannot_be_read(monkeypatch):
    kernel = FakeKernel(["icue.exe"], first_fails=True)
    kernel.install(monkeypatch)

    with pytest.raises(OSError):
        winutil.running_programs()

    assert kernel.closed == [SNAPSHOT]
