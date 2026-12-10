"""Start with Windows: a per-user Run value written and removed by the app.

No test reaches the real registry: tests/conftest.py replaces winutil._registry by an object
that raises on every use, and the tests below replace the two wrappers or the registry module.
"""
import ctypes
import os
import re
import runpy
import sys
import tempfile
import winreg
from ctypes import wintypes
from pathlib import Path

import pytest

import leanrgbcontrol.__main__ as cli
from leanrgbcontrol import winutil

REPO = Path(__file__).resolve().parent.parent


@pytest.fixture
def starter(tmp_path, monkeypatch):
    """A run-tray.pyw of a copy under tmp_path; winutil.STARTER points at it."""
    path = tmp_path / "repo" / "run-tray.pyw"
    path.parent.mkdir()
    path.write_text("")
    monkeypatch.setattr(winutil, "STARTER", path)
    return path


def _python(monkeypatch, folder, name="python.exe", pythonw=True):
    """Make sys.executable `folder/name` (not frozen), with or without a pythonw.exe beside it."""
    folder.mkdir(parents=True, exist_ok=True)
    (folder / name).write_text("")
    if pythonw:
        (folder / "pythonw.exe").write_text("")
    monkeypatch.setattr(sys, "executable", str(folder / name))
    monkeypatch.delattr(sys, "frozen", raising=False)


@pytest.fixture
def run_value(monkeypatch):
    """The two wrappers replaced by a dict: {"value": command} while the Run value exists."""
    store = {}

    def write(command):
        if command is None:
            store.pop("value", None)
        else:
            store["value"] = command

    monkeypatch.setattr(winutil, "_read_run_value", lambda: store.get("value"))
    monkeypatch.setattr(winutil, "_write_run_value", write)
    return store


def test_tests_cannot_reach_the_real_run_key():
    # Look before touching anything: were the block ever missing, this test has to fail here,
    # without a read or a write having reached the user's real Run key.
    assert winutil._registry is not winreg
    assert type(winutil._registry).__name__ == "_NoRegistry"
    with pytest.raises(AssertionError, match="real registry access in a test"):
        winutil._read_run_value()
    with pytest.raises(AssertionError, match="real registry access in a test"):
        winutil._write_run_value("x")


@pytest.mark.parametrize("folder, name", [
    (Path("Py"), "python.exe"),
    (Path("Py"), "pythonw.exe"),
    (Path("venv") / "Scripts", "python.exe"),
])
def test_autostart_command_from_source(tmp_path, monkeypatch, starter, folder, name):
    _python(monkeypatch, tmp_path / folder, name)
    expected = f'"{tmp_path / folder}\\pythonw.exe" "{tmp_path}\\repo\\run-tray.pyw"'
    assert winutil.autostart_command() == expected


def _short_path(path):
    """The 8.3 form of an existing `path`; the same path where the volume keeps no 8.3 names."""
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)      # own object: no argument types leak
    k32.GetShortPathNameW.argtypes = (wintypes.LPCWSTR, wintypes.LPWSTR, wintypes.DWORD)
    k32.GetShortPathNameW.restype = wintypes.DWORD
    buffer = ctypes.create_unicode_buffer(1024)
    assert k32.GetShortPathNameW(str(path), buffer, 1024)
    return buffer.value


def _temporary_folders(monkeypatch, windows, temp, tmp):
    """Windows' own temporary path (the fake behind winutil._windows_temp_path), %TEMP% and
    %TMP%; None unsets a variable."""
    monkeypatch.setattr(winutil, "_windows_temp_path", lambda: windows)
    for variable, value in (("TEMP", temp), ("TMP", tmp)):
        if value is None:
            monkeypatch.delenv(variable, raising=False)
        else:
            monkeypatch.setenv(variable, value)


@pytest.fixture
def frozen(tmp_path, monkeypatch):
    """Frozen, with every temporary folder moved beside tmp_path (pytest's own lies under the
    real one) and a release folder holding an empty LeanRGBControl.exe; returns that folder."""
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    temp = tmp_path / "Temp"
    temp.mkdir()
    _temporary_folders(monkeypatch, str(temp) + "\\", str(temp), str(temp))
    folder = tmp_path / "Program Files" / "LeanRGBControl"
    folder.mkdir(parents=True)
    (folder / "LeanRGBControl.exe").write_text("")
    return folder


@pytest.mark.parametrize("exe", ["LeanRGBControl-cli.exe", "LeanRGBControl.exe"])
def test_frozen_autostart_names_the_window_executable(monkeypatch, frozen, exe):
    (frozen / exe).write_text("")
    monkeypatch.setattr(sys, "executable", str(frozen / exe))
    assert winutil.autostart_command() == f'"{frozen}\\LeanRGBControl.exe" tray'


def test_frozen_autostart_refuses_when_the_window_executable_is_missing(monkeypatch, frozen):
    (frozen / "LeanRGBControl-cli.exe").write_text("")
    (frozen / "LeanRGBControl.exe").unlink()
    monkeypatch.setattr(sys, "executable", str(frozen / "LeanRGBControl-cli.exe"))
    with pytest.raises(RuntimeError, match=r"LeanRGBControl\.exe"):
        winutil.autostart_command()


@pytest.mark.parametrize("form", ["long", "short"])
def test_frozen_autostart_refuses_the_temporary_folder(tmp_path, monkeypatch, frozen, form):
    temp = tmp_path / "Temp"
    inside = temp / "Zip window" / "LeanRGBControl"
    inside.mkdir(parents=True)
    for exe in ("LeanRGBControl.exe", "LeanRGBControl-cli.exe"):
        (inside / exe).write_text("")
    monkeypatch.setattr(sys, "executable", str(inside / "LeanRGBControl-cli.exe"))
    if form == "short":
        short = _short_path(temp)
        _temporary_folders(monkeypatch, short + "\\", short, short)
    with pytest.raises(RuntimeError, match=re.escape(
            "Extract the zip first, then start LeanRGBControl from the extracted folder.")):
        winutil.autostart_command()


EXTRACT_FIRST = "Extract the zip first, then start LeanRGBControl from the extracted folder."


def _inside_a_zip_window(monkeypatch, temp):
    """sys.executable a LeanRGBControl-cli.exe in a release folder under `temp`."""
    inside = temp / "Zip window" / "LeanRGBControl"
    inside.mkdir(parents=True)
    for exe in ("LeanRGBControl.exe", "LeanRGBControl-cli.exe"):
        (inside / exe).write_text("")
    monkeypatch.setattr(sys, "executable", str(inside / "LeanRGBControl-cli.exe"))
    return inside


@pytest.mark.parametrize("catching", ["windows", "TEMP", "TMP"])
def test_frozen_autostart_refuses_any_one_temporary_folder(tmp_path, monkeypatch, frozen, catching):
    temp, other = tmp_path / "Temp", tmp_path / "Other"
    other.mkdir()
    _inside_a_zip_window(monkeypatch, temp)
    folders = {key: str(temp if key == catching else other) for key in ("windows", "TEMP", "TMP")}
    _temporary_folders(monkeypatch, folders["windows"], folders["TEMP"], folders["TMP"])
    with pytest.raises(RuntimeError, match=re.escape(EXTRACT_FIRST)):
        winutil.autostart_command()


def test_frozen_autostart_compares_temporary_folders_without_letter_case(tmp_path, monkeypatch, frozen):
    temp, other = tmp_path / "Temp", tmp_path / "Other"
    other.mkdir()
    _inside_a_zip_window(monkeypatch, temp)
    _temporary_folders(monkeypatch, str(other), str(other), str(temp).upper())
    with pytest.raises(RuntimeError, match=re.escape(EXTRACT_FIRST)):
        winutil.autostart_command()


@pytest.mark.parametrize("tmp", [None, ""])
def test_frozen_autostart_skips_an_unset_or_empty_tmp(tmp_path, monkeypatch, frozen, tmp):
    temp, other = tmp_path / "Temp", tmp_path / "Other"
    other.mkdir()
    _inside_a_zip_window(monkeypatch, temp)
    _temporary_folders(monkeypatch, str(other), str(temp), tmp)
    with pytest.raises(RuntimeError, match=re.escape(EXTRACT_FIRST)):
        winutil.autostart_command()                     # TEMP still catches it
    monkeypatch.chdir(frozen)                           # an empty one taken as "here" would refuse below
    monkeypatch.setattr(sys, "executable", str(frozen / "LeanRGBControl.exe"))
    _temporary_folders(monkeypatch, "", None if tmp is None else "", tmp)
    assert winutil.autostart_command() == f'"{frozen}\\LeanRGBControl.exe" tray'


def test_frozen_autostart_allows_a_folder_outside_every_temporary_folder(tmp_path, monkeypatch, frozen):
    temp, tmp, windows = tmp_path / "Temp", tmp_path / "Tmp", tmp_path / "Windows temp"
    for folder in (tmp, windows):
        folder.mkdir()
    _temporary_folders(monkeypatch, str(windows) + "\\", str(temp), str(tmp))
    monkeypatch.setattr(sys, "executable", str(frozen / "LeanRGBControl.exe"))
    assert winutil.autostart_command() == f'"{frozen}\\LeanRGBControl.exe" tray'


@pytest.mark.parametrize("where", ["outside", "inside"])
def test_the_temporary_folder_rule_creates_no_file(tmp_path, monkeypatch, frozen, where):
    def no_probe(*args, **kwargs):
        raise AssertionError("tempfile.gettempdir was called")

    monkeypatch.setattr(tempfile, "gettempdir", no_probe)
    temp = tmp_path / "Temp"
    if where == "inside":
        inside = _inside_a_zip_window(monkeypatch, temp)
        before = sorted(p for p in temp.rglob("*"))
        with pytest.raises(RuntimeError, match=re.escape(EXTRACT_FIRST)):
            winutil.autostart_command()
        assert sorted(p for p in temp.rglob("*")) == before
        assert inside.is_dir()
    else:
        monkeypatch.setattr(sys, "executable", str(frozen / "LeanRGBControl.exe"))
        winutil.autostart_command()
        assert list(temp.iterdir()) == []


def test_windows_temp_path_is_the_one_windows_gives(tmp_path, monkeypatch):
    folder = tmp_path / "Own temp"
    folder.mkdir()
    monkeypatch.setenv("TMP", str(folder))              # Windows reads TMP first
    got = winutil._windows_temp_path()
    assert isinstance(got, str)
    assert winutil._long_path(got).lower() == str(folder).lower()


def test_long_path_expands_a_short_form(tmp_path):
    folder = tmp_path / "a long folder name"
    folder.mkdir()
    assert winutil._long_path(_short_path(folder)).lower() == str(folder).lower()
    missing = str(tmp_path / "not there" / "x")
    assert winutil._long_path(missing) == os.path.abspath(missing)


@pytest.mark.parametrize("missing", ["pythonw.exe", "run-tray.pyw"])
def test_autostart_command_without_pythonw_raises(tmp_path, monkeypatch, starter, missing):
    _python(monkeypatch, tmp_path / "Py", pythonw=(missing != "pythonw.exe"))
    if missing == "run-tray.pyw":
        starter.unlink()
    with pytest.raises(RuntimeError, match=missing.replace(".", r"\.")):
        winutil.autostart_command()


def test_set_autostart_writes_and_deletes_the_run_value(tmp_path, monkeypatch, starter, run_value):
    _python(monkeypatch, tmp_path / "Py")
    winutil.set_autostart(True)
    assert run_value == {"value": winutil.autostart_command()}
    winutil.set_autostart(False)
    assert run_value == {}


def test_deleting_a_missing_value_is_fine(tmp_path, monkeypatch, starter, run_value):
    _python(monkeypatch, tmp_path / "Py")
    winutil.set_autostart(False)
    assert run_value == {}


@pytest.mark.parametrize("enabled", [True, False])
def test_a_registry_error_becomes_runtime_error(tmp_path, monkeypatch, starter, enabled):
    _python(monkeypatch, tmp_path / "Py")

    def denied(command):
        raise OSError(5, "Access is denied")

    monkeypatch.setattr(winutil, "_write_run_value", denied)
    with pytest.raises(RuntimeError, match="Access is denied"):
        winutil.set_autostart(enabled)


@pytest.mark.parametrize("stored, expected", [
    ("missing", False),
    ("equal", True),
    ("other case", True),
    ("other copy", False),
])
def test_autostart_enabled_only_for_this_copy(tmp_path, monkeypatch, starter, run_value, stored, expected):
    _python(monkeypatch, tmp_path / "Py")
    command = winutil.autostart_command()
    if stored == "equal":
        run_value["value"] = command
    elif stored == "other case":
        run_value["value"] = command.upper()
    elif stored == "other copy":
        run_value["value"] = command.replace("repo", "another copy")
    assert winutil.autostart_enabled() is expected


def test_autostart_enabled_is_false_when_the_command_cannot_be_built(tmp_path, monkeypatch, starter, run_value):
    _python(monkeypatch, tmp_path / "Py")
    run_value["value"] = winutil.autostart_command()
    (tmp_path / "Py" / "pythonw.exe").unlink()
    assert winutil.autostart_enabled() is False


class _RecordingRegistry:
    """A stand-in for winreg that records what the wrappers do, holding one key's values."""
    HKEY_CURRENT_USER = "HKCU"
    KEY_QUERY_VALUE = 0x1
    KEY_SET_VALUE = 0x2
    KEY_ALL_ACCESS = 0xF003F
    KEY_READ = 0x20019
    KEY_WRITE = 0x20006
    REG_SZ = 1
    REG_EXPAND_SZ = 2

    def __init__(self):
        self.calls = []
        self.values = {}

    class _Key:
        def __init__(self, root, path):
            self.root, self.path = root, path

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

    def OpenKey(self, root, path, reserved=0, access=KEY_READ):
        self.calls.append(("open", root, path))
        return self._Key(root, path)

    def CreateKeyEx(self, root, path, reserved=0, access=KEY_WRITE):
        self.calls.append(("open", root, path))
        return self._Key(root, path)

    def QueryValueEx(self, key, name):
        self.calls.append(("query", key.root, key.path, name))
        if name not in self.values:
            raise FileNotFoundError(2, "The system cannot find the file specified")
        return self.values[name]

    def SetValueEx(self, key, name, reserved, kind, data):
        self.calls.append(("set", key.root, key.path, name, kind, data))
        self.values[name] = (data, kind)

    def DeleteValue(self, key, name):
        self.calls.append(("delete", key.root, key.path, name))
        if name not in self.values:
            raise FileNotFoundError(2, "The system cannot find the file specified")
        del self.values[name]


def test_the_run_value_lives_under_hkcu_run(monkeypatch):
    fake = _RecordingRegistry()
    monkeypatch.setattr(winutil, "_registry", fake)
    run = r"Software\Microsoft\Windows\CurrentVersion\Run"
    assert winutil.RUN_KEY == run
    assert winutil._read_run_value() is None
    winutil._write_run_value("cmd")
    assert winutil._read_run_value() == "cmd"
    winutil._write_run_value(None)
    assert winutil._read_run_value() is None
    winutil._write_run_value(None)   # a missing value is fine
    writes = [c for c in fake.calls if c[0] in ("set", "delete")]
    assert writes == [
        ("set", "HKCU", run, "LeanRGBControl", fake.REG_SZ, "cmd"),
        ("delete", "HKCU", run, "LeanRGBControl"),
        ("delete", "HKCU", run, "LeanRGBControl"),
    ]
    assert {(c[1], c[2]) for c in fake.calls} == {("HKCU", run)}


@pytest.mark.parametrize("stored", [(7, 4), (["a", "b"], 7), (b"bytes", 3)])
def test_a_run_value_that_is_not_text_reads_as_missing(tmp_path, monkeypatch, starter, stored):
    _python(monkeypatch, tmp_path / "Py")
    fake = _RecordingRegistry()
    fake.values["LeanRGBControl"] = stored          # (data, type): a number, several strings, bytes
    monkeypatch.setattr(winutil, "_registry", fake)
    assert winutil._read_run_value() is None
    assert winutil.autostart_enabled() is False


def test_a_run_key_that_may_not_be_read_shows_as_off(tmp_path, monkeypatch, starter):
    _python(monkeypatch, tmp_path / "Py")

    def denied():
        raise PermissionError(5, "Access is denied")

    monkeypatch.setattr(winutil, "_read_run_value", denied)
    assert winutil.autostart_enabled() is False


# Windows honours the command line of a Run value only up to 260 characters.

def test_the_limit_is_the_one_windows_documents():
    assert winutil.RUN_COMMAND_LIMIT == 260


@pytest.mark.parametrize("from_exe", [False, True])
def test_a_command_longer_than_windows_allows_is_refused(tmp_path, monkeypatch, request, starter, run_value, from_exe):
    _python(monkeypatch, tmp_path / "Py")
    if from_exe:
        folder = request.getfixturevalue("frozen")
        monkeypatch.setattr(sys, "executable", str(folder / "LeanRGBControl.exe"))
    command = winutil.autostart_command()
    monkeypatch.setattr(winutil, "RUN_COMMAND_LIMIT", len(command))
    assert winutil.autostart_command() == command               # exactly the limit is allowed
    monkeypatch.setattr(winutil, "RUN_COMMAND_LIMIT", len(command) - 1)
    with pytest.raises(RuntimeError, match="too long"):
        winutil.autostart_command()
    with pytest.raises(RuntimeError, match="too long"):
        winutil.set_autostart(True)
    assert run_value == {}                                      # nothing was stored
    run_value["value"] = command
    assert winutil.autostart_enabled() is False                 # never shown as on
    winutil.set_autostart(False)                                # and it can still be switched off
    assert run_value == {}


@pytest.mark.parametrize("argv, expected", [
    (["run-tray.pyw"], ["tray"]),
    (["run-tray.pyw", "--show"], ["tray", "--show"]),
])
def test_run_tray_starts_the_tray(monkeypatch, argv, expected):
    got = []

    def fake_main(args):
        got.append(args)
        return 0

    monkeypatch.setattr(cli, "main", fake_main)
    monkeypatch.setattr(sys, "argv", argv)
    with pytest.raises(SystemExit) as exit_:
        runpy.run_path(str(REPO / "run-tray.pyw"), run_name="__main__")
    assert exit_.value.code == 0
    assert got == [expected]
