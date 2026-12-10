"""LeanRGBControl: static colours for Corsair RGB devices.

    pythonw -m leanrgbcontrol tray          tray icon + settings window (what Start with Windows runs)
    python -m leanrgbcontrol tray --show    same, and open the window straight away
    python -m leanrgbcontrol hold           headless: apply config.json and keep devices alive
    python -m leanrgbcontrol                apply config.json once and exit
    python -m leanrgbcontrol set 004DFF     set the colour for all devices (saved to config.json)
    python -m leanrgbcontrol release        hand lighting back to onboard effects
    python -m leanrgbcontrol list           show detected devices
    python -m leanrgbcontrol apply          apply config.json once and exit
    python -m leanrgbcontrol autostart on   start with Windows (off: no longer)

The Windows release runs main_window (LeanRGBControl.exe, no console: the tray, Start with
Windows, the version and the self-check) and main_console (LeanRGBControl-cli.exe: every
command but the tray; no arguments print the help).
"""
import argparse
import contextlib
import io
import logging
import sys
import time

from . import __version__, discovery, hidutil, instance, names, selfcheck, winutil
from . import engine as eng

# The commands that reach a device or the settings; they hold names.COMMAND_MUTEX also from
# source (None: no command, which applies once from source). The windowed program refuses all
# but None. Both entries of the Windows release hold it for every start.
_CONSOLE_COMMANDS = ("list", "set", "release", "hold", "apply")
_COMMAND_NAME_COMMANDS = (None, *_CONSOLE_COMMANDS)
_command_handles = []        # handles of names.COMMAND_MUTEX, held for the life of the process


def _version_line():
    return f"{names.APP_NAME} {__version__}"


def _unknown_command_text():
    return f"{names.APP_NAME} was started with a command it does not know. See README.txt."


def _console_command_text():
    return f"This command runs in {names.CONSOLE_EXE}, in the same folder."


def _tray_in_console_text():
    return f"Use {names.WINDOW_EXE} for the tray app."


def apply_once(cfg, retries=1):
    for attempt in range(retries + 1):
        found = discovery.find_lights(cfg)
        if found or attempt == retries:
            break
        time.sleep(2)
    if not found:
        print("No supported devices found.")
        return False
    colours = eng.effective_colours(cfg, [light.key for light in found])
    ok = True
    for light in found:
        try:
            if cfg["mode"] == "onboard":
                light.release()
                print(f"{light.name}: onboard effects")
            else:
                light.set_color(colours[light.key])
                print(f"{light.name}: #{'%02X%02X%02X' % colours[light.key]}")
        except Exception as exc:
            ok = False
            print(f"{light.name}: FAILED ({exc})")
        finally:
            try:
                light.close()
            except Exception as exc:
                logging.warning("%s: close failed (%s)", light.name, exc)
    return ok


def run_tray(show):
    """Run the tray app. An error that ends it is logged and shown in a message box: started
    without a console (pythonw, Start with Windows), it would otherwise end without a word.
    The window sets up the log file itself, once it knows it is the only copy."""
    try:
        from . import ui
        return ui.run(show=show)
    except Exception as exc:
        logging.getLogger(__name__).exception("%s stopped because of an error", names.APP_NAME)
        text = f"{names.APP_NAME} stopped because of an error.\n\n{type(exc).__name__}: {exc}"
        log_file = eng.active_log_file()        # only a log this run is writing has the details
        if log_file is not None:
            text += f"\n\nThe log has the details:\n{log_file}"
        try:
            winutil.message_box(names.APP_NAME, text)
        except Exception:
            pass                                # the error is in the log; the exit code still says so
        return 1


def _parser():
    p = argparse.ArgumentParser(prog="leanrgbcontrol", description="Static colours for Corsair devices.")
    p.add_argument("-v", "--verbose", action="store_true")
    p.add_argument("--version", action="version", version=_version_line())
    p.add_argument("--retries", type=int, default=1, help="retry detection this many times")
    p.add_argument("--self-check", action="store_true",
                   help="check that everything the tray app needs loads, then exit; touches no device")
    sub = p.add_subparsers(dest="cmd")
    t = sub.add_parser("tray", help="tray icon + settings window")
    t.add_argument("--show", action="store_true", help="open the window on start")
    s = sub.add_parser("set", help="set and save one colour for all devices")
    s.add_argument("color", help="RRGGBB hex, e.g. 004DFF")
    sub.add_parser("release", help="return devices to their onboard lighting")
    sub.add_parser("list", help="list detected devices")
    sub.add_parser("hold", help="headless: apply, then keep devices alive")
    sub.add_parser("apply", help="apply the settings once and exit")
    a = sub.add_parser("autostart", help="start with Windows, or no longer")
    a.add_argument("state", choices=("on", "off"))
    return p


def _hold_command_name():
    """Create or open names.COMMAND_MUTEX and keep the handle until the process ends.

    It refuses nothing (a second command runs as well); its only reader is the installer,
    which must not replace the program's files under a running command. A name that cannot
    be made is no reason to stop. Once held, a second call keeps the one handle.
    """
    if _command_handles:
        return
    handle = instance.hold_mutex(names.COMMAND_MUTEX)
    if handle is not None:
        _command_handles.append(handle)


def _autostart(state):
    """Write or delete the Run value; the error text, or None."""
    try:
        winutil.set_autostart(state == "on")
    except RuntimeError as exc:
        return str(exc)
    return None


def main_console(argv):
    """The command-line program: every command but the tray; no arguments print the help.

    Every start holds the command name first, whatever the arguments, so that setup sees it.
    """
    _hold_command_name()
    parser = _parser()
    args = parser.parse_args(argv)
    if args.self_check:
        return main(argv)                       # one line per check; the self-check takes no name itself
    if args.cmd is None:
        parser.print_help()                     # a double-click must not drive the devices beside the tray
        return 0
    if args.cmd == "tray":
        print(_tray_in_console_text(), file=sys.stderr)
        return 2
    return main(argv)


def main_window(argv):
    """The windowed program: no console, so every answer is a message box or the exit code.

    Goes by the parsed command: no arguments or `tray` start the tray (the window shown
    without arguments), `autostart` writes or deletes the Run value, `--version` shows the
    version; the commands of the command-line program and anything that does not parse are
    refused with a box and exit 2, before anything else is built. Every start holds the
    command name first, so that a box waiting for a click counts as running for setup.
    """
    _hold_command_name()
    caught = io.StringIO()
    try:
        with contextlib.redirect_stdout(caught), contextlib.redirect_stderr(caught):
            args = _parser().parse_args(argv)
    except SystemExit as exc:
        if exc.code == 0 and caught.getvalue().rstrip("\n") == _version_line():
            winutil.message_box(names.APP_NAME, _version_line(), icon=winutil.MB_ICONINFORMATION)
            return 0
        winutil.message_box(names.APP_NAME, _unknown_command_text())
        return 2
    if args.self_check:
        return selfcheck.run(lambda line: None)  # the exit code says it all; no box
    if args.cmd in _CONSOLE_COMMANDS:
        winutil.message_box(names.APP_NAME, _console_command_text())
        return 2
    if args.cmd == "autostart":
        error = _autostart(args.state)
        if error is not None:
            winutil.message_box(names.APP_NAME, error)
            return 1
        return 0
    if args.cmd is None:
        return main([*argv, "tray", "--show"])
    return main(argv)


def main(argv=None):
    args = _parser().parse_args(argv)
    if args.self_check:
        return selfcheck.run(print)             # before any log set-up; wins over any command

    level = logging.DEBUG if args.verbose else logging.WARNING
    if sys.stderr is not None:
        logging.basicConfig(level=level, format="%(message)s")
    else:
        logging.getLogger().setLevel(level)     # no console: a stream handler would have nowhere to write
    if args.cmd == "autostart":
        error = _autostart(args.state)
        if error is not None:
            print(error, file=sys.stderr)
            return 1
        return 0
    if args.cmd in _COMMAND_NAME_COMMANDS:
        _hold_command_name()                    # before any device or settings access
    if args.cmd == "tray":
        return run_tray(args.show)              # the window reads the settings itself
    cfg = eng.load_config()

    if args.cmd == "list":
        for light in discovery.find_lights(cfg):
            key, label, subtitle = eng.describe(light)
            print(f"{key:12} {label}  ({subtitle})")
        return 0
    if args.cmd == "release":
        cfg["mode"] = "onboard"
        return 0 if apply_once(cfg) else 1
    if args.cmd == "hold":
        kind, _ = winutil.single_instance(None)
        if kind != winutil.FIRST:
            print(winutil.refusal_text(kind, hold=True), file=sys.stderr)
            return 1
        eng.setup_file_logging()                # only now: a refused hold opens no log
        engine = eng.Engine(on_status=lambda s: logging.info("%s", s))
        engine.start(cfg)
        try:
            while True:
                time.sleep(3600)
        except KeyboardInterrupt:
            engine.stop()
        return 0
    if args.cmd == "set":
        hidutil.parse_color(args.color)
        cfg.update(color=args.color.lstrip("#").upper(), sync=True, mode="colour", active_preset=None)
        eng.save_config(cfg)
        print("Saved. If the tray app is running, it picks this up on its next restart; use the window instead.")
    return 0 if apply_once(cfg, retries=args.retries) else 1


if __name__ == "__main__":
    sys.exit(main())
