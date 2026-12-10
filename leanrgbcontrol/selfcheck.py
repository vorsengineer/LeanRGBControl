"""The self-check (`--self-check`): can this copy load what the tray app needs?

The build runs it on each built program. It takes no instance or command name, opens no device,
sets up no log, writes nothing and opens no window. Every check runs inside a catch for any
exception, which counts as a failed check, so it never ends in an error box. Imports nothing of
the app at module level; the checks import what they look at.
"""
import importlib
import importlib.util
import os
import sys

# The read-only tools, which a built program must not hold; named from their bare names so no
# module of the app spells a tool's module name as text.
_TOOLS = ("onboard", "storetrial")


def _ui():
    importlib.import_module(f"{__package__}.ui")


def _tcl():
    import tkinter
    interpreter = tkinter.Tcl()         # Tcl only: no window, and not the default root
    try:
        interpreter.eval("info patchlevel")
    finally:
        interpreter = None              # deleted with its last reference (Tcl() has no destroy)


def _tk_library():
    folder = os.environ.get("TK_LIBRARY")
    if folder and not os.path.isfile(os.path.join(folder, "tk.tcl")):
        raise FileNotFoundError(f"tk.tcl is not in {folder}")


def _imagingtk():
    importlib.import_module("PIL._imagingtk")


def _hid():
    importlib.import_module("hid")


def _pystray_on_disk():
    import pystray
    path = pystray.__file__ or ""
    if not (path.endswith(".py") and os.path.isfile(path)):
        raise FileNotFoundError(f"pystray is not a .py file on disk ({path or 'no file'})")


def _no_bytecode():
    if not sys.dont_write_bytecode:
        raise RuntimeError("bytecode writing is on")


def _no_tools():
    found = [name for name in (f"{__package__}.{tool}" for tool in _TOOLS)
             if importlib.util.find_spec(name) is not None]
    if found:
        raise RuntimeError(f"found {', '.join(found)}")


_CHECKS = (
    ("ui", _ui),
    ("tcl", _tcl),
    ("tk library", _tk_library),
    ("imagingtk", _imagingtk),
    ("hid", _hid),
    ("pystray on disk", _pystray_on_disk),
)
_FROZEN_CHECKS = (
    ("no bytecode", _no_bytecode),
    ("no tools", _no_tools),
)


def run(write):
    """Run every check, calling `write(line)` once for each; 0 when all pass, else 1.

    A line is "ok   <name>" or "FAIL <name>: <ExceptionType>: <text>". The last two checks run
    only in a built program (sys.frozen).
    """
    checks = _CHECKS + (_FROZEN_CHECKS if getattr(sys, "frozen", False) else ())
    failed = False
    for name, check in checks:
        try:
            check()
        except KeyboardInterrupt:
            raise
        except BaseException as exc:
            failed = True
            write(f"FAIL {name}: {type(exc).__name__}: {exc}")
        else:
            write(f"ok   {name}")
    return 1 if failed else 0
