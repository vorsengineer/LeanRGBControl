"""Windows helpers: Start with Windows, single instance, theme detection, dark title bar, process list."""
import ctypes
import os
import sys
import threading
import winreg
from ctypes import wintypes
from pathlib import Path

from . import instance, names

STARTER = Path(__file__).resolve().parent.parent / "run-tray.pyw"   # what the Run value starts, from source
RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"   # under HKEY_CURRENT_USER
RUN_VALUE = names.APP_NAME
RUN_COMMAND_LIMIT = 260      # Windows honours the command line of a Run value only up to this length
_registry = winreg  # used only by _read_run_value and _write_run_value; tests replace it


def _read_run_value():
    """The command stored in this app's Run value, or None when the value (or the key) is missing."""
    reg = _registry
    try:
        with reg.OpenKey(reg.HKEY_CURRENT_USER, RUN_KEY, 0, reg.KEY_QUERY_VALUE) as key:
            value, _kind = reg.QueryValueEx(key, RUN_VALUE)
    except FileNotFoundError:
        return None
    return value if isinstance(value, str) else None


def _write_run_value(command):
    """Store `command` as this app's Run value (REG_SZ); None deletes the value, and a missing one is fine."""
    reg = _registry
    if command is None:
        try:
            with reg.OpenKey(reg.HKEY_CURRENT_USER, RUN_KEY, 0, reg.KEY_SET_VALUE) as key:
                reg.DeleteValue(key, RUN_VALUE)
        except FileNotFoundError:
            pass
        return
    with reg.CreateKeyEx(reg.HKEY_CURRENT_USER, RUN_KEY, 0, reg.KEY_SET_VALUE) as key:
        reg.SetValueEx(key, RUN_VALUE, 0, reg.REG_SZ, command)


def _long_path(path):
    """`path` made absolute, with every short (8.3) part in its long form; os.path.abspath of
    it when Windows cannot say (a path that does not exist)."""
    path = os.path.abspath(path)
    size = 1024
    while True:
        buffer = ctypes.create_unicode_buffer(size)
        length = _k32.GetLongPathNameW(path, buffer, size)
        if length == 0:
            return path
        if length < size:
            return buffer.value
        size = length                           # too small: the length asked for, with its terminator


def _windows_temp_path():
    """Windows' own temporary path (GetTempPathW: TMP, then TEMP, then others), or "" when
    Windows cannot say. Creates nothing; tests replace it."""
    size = 1024
    while True:
        buffer = ctypes.create_unicode_buffer(size)
        length = _k32.GetTempPathW(size, buffer)
        if length == 0:
            return ""
        if length < size:
            return buffer.value
        size = length + 1


def _temporary_folders():
    """Every temporary folder Windows might use, as long absolute paths: Windows' own path,
    %TEMP% and %TMP%; empty or unset ones are skipped."""
    found = (_windows_temp_path(), os.environ.get("TEMP"), os.environ.get("TMP"))
    return [_long_path(folder) for folder in found if folder]


def _is_within(path, folder):
    """True when `path` is `folder` or lies under it, letter case ignored."""
    path, folder = os.path.normcase(path), os.path.normcase(folder)
    try:
        return os.path.commonpath([path, folder]) == folder
    except ValueError:                          # different drives
        return False


def autostart_command():
    """The command the Run value holds for this copy; RuntimeError when it cannot be built.

    From an executable: the windowed LeanRGBControl.exe in the folder of sys.executable with
    `tray`, also when the command-line program asks; refused when that folder lies under any
    temporary folder Windows might use (_temporary_folders: a program started from inside a
    zip window runs from there, and the folder vanishes later) or LeanRGBControl.exe is not in it. From source: the windowless
    pythonw.exe beside sys.executable (also in a venv's Scripts folder) with the full path of
    run-tray.pyw. Both paths in double quotes. A command longer than RUN_COMMAND_LIMIT is
    refused: Windows would not start it, and the box would show on for nothing.
    """
    if getattr(sys, "frozen", False):
        folder = Path(sys.executable).parent
        here = _long_path(str(folder))
        if any(_is_within(here, temp) for temp in _temporary_folders()):
            raise RuntimeError(f"Extract the zip first, then start {names.APP_NAME} from the extracted folder.")
        window = folder / names.WINDOW_EXE
        if not window.is_file():
            raise RuntimeError(f"{names.WINDOW_EXE} was not found in {folder}.")
        command = f'"{window}" tray'
    else:
        pythonw = Path(sys.executable).parent / "pythonw.exe"
        if not pythonw.is_file():
            raise RuntimeError(f"pythonw.exe was not found in {pythonw.parent}.")
        if not STARTER.is_file():
            raise RuntimeError(f"run-tray.pyw was not found in {STARTER.parent}.")
        command = f'"{pythonw}" "{STARTER}"'
    if len(command) > RUN_COMMAND_LIMIT:
        raise RuntimeError(f"The folder path of {names.APP_NAME} is too long for Start with Windows: the start "
                           f"command has {len(command)} characters and Windows allows {RUN_COMMAND_LIMIT}. "
                           f"Move {names.APP_NAME} to a folder with a shorter path.")
    return command


def autostart_enabled():
    """True when the Run value exists and holds this copy's command (letter case ignored); False on any error."""
    try:
        stored = _read_run_value()
        if stored is None:
            return False
        return os.path.normcase(stored) == os.path.normcase(autostart_command())
    except (OSError, RuntimeError):
        return False


def set_autostart(enabled):
    """Write this copy's Run value, or delete it (a missing value is fine). RuntimeError on failure."""
    try:
        _write_run_value(autostart_command() if enabled else None)
    except OSError as exc:
        raise RuntimeError(exc.strerror or str(exc)) from exc


_k32 = ctypes.WinDLL("kernel32", use_last_error=True)
_k32.CreateEventW.restype = wintypes.HANDLE
_k32.OpenEventW.restype = wintypes.HANDLE
_k32.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
_k32.GetLongPathNameW.argtypes = (wintypes.LPCWSTR, wintypes.LPWSTR, wintypes.DWORD)
_k32.GetLongPathNameW.restype = wintypes.DWORD
_k32.GetTempPathW.argtypes = (wintypes.DWORD, wintypes.LPWSTR)
_k32.GetTempPathW.restype = wintypes.DWORD
ERROR_NO_MORE_FILES = 18
EVENT_MODIFY_STATE = 0x0002
TH32CS_SNAPPROCESS = 0x00000002
INVALID_HANDLE_VALUE = ctypes.c_void_p(-1).value

# Executable names (lower case) of other programs that drive RGB devices; a store is refused while one runs.
RGB_PROGRAMS = frozenset({"signalrgb.exe", "icue.exe", "openrgb.exe", "armourycrate.exe"})


class PROCESSENTRY32W(ctypes.Structure):
    _fields_ = [
        ("dwSize", wintypes.DWORD),
        ("cntUsage", wintypes.DWORD),
        ("th32ProcessID", wintypes.DWORD),
        ("th32DefaultHeapID", ctypes.c_size_t),
        ("th32ModuleID", wintypes.DWORD),
        ("cntThreads", wintypes.DWORD),
        ("th32ParentProcessID", wintypes.DWORD),
        ("pcPriClassBase", wintypes.LONG),
        ("dwFlags", wintypes.DWORD),
        ("szExeFile", wintypes.WCHAR * 260),
    ]


def apps_use_light_theme():
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Microsoft\Windows\CurrentVersion\Themes\Personalize") as k:
            return bool(winreg.QueryValueEx(k, "AppsUseLightTheme")[0])
    except OSError:
        return False


def dark_title_bar(hwnd, dark=True):
    try:
        value = ctypes.c_int(1 if dark else 0)
        for attr in (20, 19):  # DWMWA_USE_IMMERSIVE_DARK_MODE (newer, older builds)
            if ctypes.windll.dwmapi.DwmSetWindowAttribute(wintypes.HWND(hwnd), attr, ctypes.byref(value), ctypes.sizeof(value)) == 0:
                break
    except Exception:
        pass


def running_programs():
    """Lower-case executable names of every process this user can see. OSError when the list cannot be read."""
    snapshot = _k32.CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0)
    if snapshot is None or snapshot == INVALID_HANDLE_VALUE:
        raise OSError(ctypes.get_last_error(), "could not take a snapshot of the process list")
    handle = wintypes.HANDLE(snapshot)
    try:
        entry = PROCESSENTRY32W()
        entry.dwSize = ctypes.sizeof(PROCESSENTRY32W)
        if not _k32.Process32FirstW(handle, ctypes.byref(entry)):
            raise OSError(ctypes.get_last_error(), "could not read the process list")
        names = set()
        while True:
            names.add(entry.szExeFile.lower())
            if not _k32.Process32NextW(handle, ctypes.byref(entry)):
                error = ctypes.get_last_error()
                if error != ERROR_NO_MORE_FILES:
                    raise OSError(error, "could not read the process list")
                return names
    finally:
        _k32.CloseHandle(handle)


def other_rgb_programs(running=None):
    """Sorted names in RGB_PROGRAMS that are running, compared without case.

    `running` None reads the process list; an OSError from that is passed on.
    """
    if running is None:
        running = running_programs()
    return sorted(RGB_PROGRAMS & {name.lower() for name in running})


FIRST = "first"          # no other copy runs; the name is held for the life of the process
SECOND = "second"        # another LeanRGBControl runs
UNSURE = "unsure"        # the name could not be made; never taken for "first"
_held = []               # handles held for the life of the process
MB_ICONWARNING = 0x30         # the icons message_box allows: refusals and errors
MB_ICONINFORMATION = 0x40     # the version
_MB_SETFOREGROUND = 0x10000   # started at logon without a console, the box could open behind other windows
_WAIT_SIGNALLED = 0


def single_instance(on_show):
    """Find out whether this copy may start, as (kind, shown).

    Holds this app's mutex, made through instance.create_mutex with the name read from
    `names` now. `shown` is True only for SECOND when the other
    copy's show event was there and has been set. With `on_show` None (hold, which has no
    window of its own) a FIRST makes no show event and a SECOND does not set the other copy's;
    otherwise a FIRST makes one and a thread that calls `on_show` each time it is set.
    """
    kind, new = instance.create_mutex(names.INSTANCE_MUTEX)
    if kind == instance.EXISTS:
        ev = None
        if on_show is not None:
            ev = _k32.OpenEventW(EVENT_MODIFY_STATE, False, names.SHOW_EVENT)
        if ev:
            _k32.SetEvent(wintypes.HANDLE(ev))
            _k32.CloseHandle(wintypes.HANDLE(ev))
        return SECOND, bool(ev)
    if kind != instance.MADE:
        return UNSURE, False
    _held.append(new)
    if on_show is not None:
        ev = _k32.CreateEventW(None, False, False, names.SHOW_EVENT)
        if ev:
            _held.append(ev)

            def wait():
                # a wait that fails ends the thread; it must never turn into a busy loop
                while _k32.WaitForSingleObject(wintypes.HANDLE(ev), 0xFFFFFFFF) == _WAIT_SIGNALLED:
                    on_show()

            threading.Thread(target=wait, name="show-listener", daemon=True).start()
    return FIRST, False


def refusal_text(kind, hold=False):
    """The text shown when this copy may not start: UNSURE, or SECOND when the other copy's
    window could not be asked to show (a hold, a survey or trial tool, a copy that is still
    starting, or one this copy may not signal). With `hold` True, the line hold prints for
    SECOND. Any other kind raises ValueError."""
    if kind == UNSURE:
        return f"{names.APP_NAME} could not check whether another copy is running, and did not start."
    if kind == SECOND:
        if hold:
            return f"{names.APP_NAME} is already running. Stop it first."
        return f"{names.APP_NAME}, or one of its tools, is already running. Stop it first."
    raise ValueError(f"no refusal for {kind!r}")


def _message_box_w(owner, text, title, flags):
    return ctypes.windll.user32.MessageBoxW(owner, text, title, flags)


def message_box(title, text, icon=MB_ICONWARNING):
    """Show a Windows message box, in front, and wait for it to be closed; needs no Tk.

    `icon` is MB_ICONWARNING (the default) or MB_ICONINFORMATION; anything else is a ValueError.
    """
    if icon not in (MB_ICONWARNING, MB_ICONINFORMATION):
        raise ValueError(f"no message box icon {icon!r}")
    _message_box_w(None, text, title, icon | _MB_SETFOREGROUND)
