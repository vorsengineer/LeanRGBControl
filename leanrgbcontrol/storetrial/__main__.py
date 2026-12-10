"""Command line of the store trial: python -m leanrgbcontrol.storetrial {check,store,restore}.

Start-up checks, in this order, before anything is sent to the keyboard: the arguments; the
tray app's instance name, taken and held for the whole run; the K100 RGB AIR found exactly
once on its cable interface; report lengths input 1025 and output 1025; the output folder.
From before the keyboard is opened until the summary is printed, Ctrl+C only asks the run to
stop, and once the write packet is handed over it is not acted on until the read-back is done.
The tool sets up no logging and is not imported by the tray app or the survey tool.
"""
import argparse
import functools
import re
import sys
import threading
from types import SimpleNamespace

from leanrgbcontrol import catalog, names
from leanrgbcontrol import wire_bragi as wb
from leanrgbcontrol.onboard.__main__ import Deps, Refusal, _check_folder, _find_device
from leanrgbcontrol.onboard.session import Session
from leanrgbcontrol.storetrial import images, report, steps
from leanrgbcontrol.storetrial.guard import TrialLink

EXIT_DONE = 0                 # check finished; stored and verified; or nothing needed writing
EXIT_REFUSED = 2              # refused before anything was sent
EXIT_STOPPED = 3              # stopped; no write packet was handed to the keyboard
EXIT_NOT_CONFIRMED = 4        # hardware mode could not be confirmed at the end (and 5 does not apply)
EXIT_WRITE_UNVERIFIED = 5     # a write packet was handed over and the outcome is not "stored and verified"

DEVICE = "k100air"
EXPECTED_LENGTHS = (1025, 1025)          # input, output, with the report id
MAX_ACCEPT_LENGTH = 4096
COMMANDS = {
    "check": "read 6D61 and 6D62 twice each and say what 6D62 holds; writes nothing",
    "store": "write the static colour --colour RRGGBB to 6D62 once, and read it back",
    "restore": "write the factory content to 6D62 once, and read it back",
}
HANDED_LINE = ("Write sent. Do not unplug or switch off the keyboard until this run has ended "
               "(it can take up to about a minute).")      # printed as soon as the write packet is handed over
_COLOUR = re.compile(r"[0-9A-Fa-f]{6}")


# Arguments

def _colour(text: str) -> tuple[int, int, int]:
    if not _COLOUR.fullmatch(text):
        raise argparse.ArgumentTypeError(f"{text!r} is not six hex digits RRGGBB (no #)")
    return int(text[0:2], 16), int(text[2:4], 16), int(text[4:6], 16)


def _accept_length(text: str) -> int:
    if not (text.isascii() and text.isdigit()) or not 1 <= int(text) <= MAX_ACCEPT_LENGTH:
        raise argparse.ArgumentTypeError(f"{text!r} is not a decimal number from 1 to {MAX_ACCEPT_LENGTH}")
    return int(text)


def _parser() -> argparse.ArgumentParser:
    command_lines = "\n".join(f"  {name:<8} {text}" for name, text in COMMANDS.items())
    parser = argparse.ArgumentParser(
        prog="python -m leanrgbcontrol.storetrial",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        description=(
            "A trial on the K100 RGB AIR connected by cable: write its stored lighting effect\n"
            "(file 6D62) once, read it back, and the way back to the factory content.\n"
            "store and restore send at most one write packet per run, never a second time.\n"
            "Quit the tray app first. The keyboard is left in hardware mode at the end.\n"
            "After a write, wait at least 30 seconds before unplugging the keyboard or\n"
            "switching it off."
        ),
        epilog=(
            f"commands:\n{command_lines}\n\n"
            "exit codes: 0 done; 2 refused before anything was sent; 3 stopped, nothing\n"
            "written; 4 hardware mode not confirmed; 5 a write was sent and the outcome is\n"
            "not \"stored and verified\" (5 wins over 4)."
        ),
    )
    parser.add_argument("command", choices=list(COMMANDS), help="one of: " + ", ".join(COMMANDS))
    parser.add_argument("--colour", type=_colour, metavar="RRGGBB", help="store only: the colour, six hex digits")
    parser.add_argument("--accept-length", type=_accept_length, metavar="N",
                        help="restore only: write also when 6D62 announces N bytes instead of 136")
    parser.add_argument("--out", metavar="FOLDER",
                        help="where to save (default %%LOCALAPPDATA%%\\" + names.APP_NAME + r"\onboard\...); "
                             "not inside a git repository")
    return parser


def _parse(argv):
    parser = _parser()
    args = parser.parse_args(argv)
    if args.command == "store" and args.colour is None:
        parser.error("store needs --colour RRGGBB")
    if args.command != "store" and args.colour is not None:
        parser.error("--colour is for store only")
    if args.command != "restore" and args.accept_length is not None:
        parser.error("--accept-length is for restore only")
    return args


# Start-up checks

def _check_lengths(path, deps) -> tuple[int, int]:
    try:
        lengths = tuple(deps.report_lengths(path))
    except OSError as exc:
        raise Refusal(f"the report lengths could not be read ({exc})") from None
    if lengths != EXPECTED_LENGTHS:
        raise Refusal(f"report lengths found: input {lengths[0]}, output {lengths[1]}; this tool needs "
                      f"input {EXPECTED_LENGTHS[0]}, output {EXPECTED_LENGTHS[1]}")
    return lengths


# The run

def exit_code(result) -> int:
    """The exit code. Once a write packet was handed over, only the outcome and the mode count:
    5 unless stored and verified; then 4 when hardware mode was not confirmed, else 0. Never 3
    ("no write packet handed"), whatever stopped the run afterwards.
    """
    mode_not_confirmed = result.leave_unanswered is not None and result.mode_after != wb.MODE_HARDWARE
    if result.write_handed:
        if result.outcome != steps.STORED:
            return EXIT_WRITE_UNVERIFIED
        return EXIT_NOT_CONFIRMED if mode_not_confirmed else EXIT_DONE
    if mode_not_confirmed:
        return EXIT_NOT_CONFIRMED
    if result.stopped:
        return EXIT_STOPPED
    return EXIT_DONE


def _refused(message: str) -> int:
    print(f"Refused, nothing was sent to the keyboard: {message}", file=sys.stderr)
    return EXIT_REFUSED


def main(argv=None, *, deps=None) -> int:
    deps = deps if deps is not None else Deps()
    try:
        args = _parse(argv)
    except SystemExit as exc:                     # argparse: --help, or bad arguments
        return exc.code if isinstance(exc.code, int) else EXIT_REFUSED

    release = None
    try:
        try:
            release = deps.take_mutex()
            if release is None:
                raise Refusal("the tray app is running; quit it first")
            product = next(p for p in catalog.PRODUCTS if p.key == DEVICE)
            path, product_id = _find_device(product, deps)
            lengths = _check_lengths(path, deps)
            folder = _check_folder(SimpleNamespace(out=args.out, device=DEVICE, stage=args.command), deps)
        except Refusal as exc:
            return _refused(str(exc))

        stop_asked = threading.Event()
        restore_ctrl_c = deps.on_ctrl_c(stop_asked.set)        # from here Ctrl+C only asks to stop
        try:
            return _run(args, deps, product, path, product_id, lengths, folder, stop_asked)
        finally:
            restore_ctrl_c()
    finally:
        if release is not None:
            release()


def _image(args) -> bytes | None:
    """The one image this run may write: none for check."""
    if args.command == "store":
        return images.static_image(args.colour)
    if args.command == "restore":
        return images.FACTORY_IMAGE
    return None


def _run(args, deps, product, path, product_id, lengths, folder, stop_asked) -> int:
    """Open the keyboard, run the command, close it, write the report, print the summary."""
    try:
        device = deps.open_path(path)
    except OSError as exc:
        return _refused(f"{product.label} could not be opened ({exc})")
    try:
        try:
            folder.mkdir(parents=True, exist_ok=True)
            link = TrialLink(device, in_len=lengths[0], out_len=lengths[1], image=_image(args))
            switch = steps.StopSwitch(stop_asked.is_set)
            session = Session(link, clock=deps.clock, interrupted=switch)
        except OSError as exc:
            return _refused(f"{folder} could not be created ({exc})")
        except Exception as exc:
            return _refused(f"internal error: {type(exc).__name__}")
        if args.command == "check":
            print(f"check on {product.label}: running, read only (Ctrl+C stops it)")
        else:
            print(f"{args.command} on {product.label}: running; it can take up to about a minute, and the "
                  "keyboard must stay connected until the summary appears (Ctrl+C stops it before the write; "
                  "once the write is sent it is not acted on until the read-back is done)", flush=True)
        result = _run_command(args, session, link, switch, folder, deps)
    finally:
        _close_quietly(device)

    code = exit_code(result)
    saved = True
    try:
        report.write(result, folder, lengths=lengths, product_id=product_id)
    except Exception as exc:
        print(f"the report could not be written: {type(exc).__name__}", file=sys.stderr)
        saved = False
        # A handed write without its record is never "done", and never "nothing written" (3).
        code = EXIT_WRITE_UNVERIFIED if result.write_handed else max(code, EXIT_STOPPED)
    try:
        print(report.summary(result, folder, saved=saved))
    except Exception as exc:
        _summary_fallback(result, exc)
    return code


def _summary_fallback(result, exc: Exception) -> None:
    """One line on stderr when the summary could not be built or printed; never raises."""
    if result.outcome:
        what = f"outcome: {result.outcome}"
    elif result.stopped:
        what = f"stopped: {result.stopped}"
    else:
        what = "nothing needed writing" if result.already_equal else "finished"
    line = (f"The summary could not be shown ({type(exc).__name__}); {what}; "
            f"write packet handed to the keyboard: {'yes' if result.write_handed else 'no'}")
    try:
        print(line.encode("ascii", "backslashreplace").decode("ascii"), file=sys.stderr)
    except Exception:
        pass


def _say_handed() -> None:
    print(HANDED_LINE, flush=True)


def _run_command(args, session, link, switch, folder, deps):
    if args.command == "check":
        return steps.run_check(session, clock=deps.clock)
    save_before = functools.partial(report.save_before, folder)
    if args.command == "store":
        return steps.run_store(session, link, switch, args.colour, save_before=save_before,
                               clock=deps.clock, sleep=deps.sleep, on_handed=_say_handed)
    return steps.run_restore(session, link, switch, accept_length=args.accept_length,
                             save_before=save_before, clock=deps.clock, sleep=deps.sleep, on_handed=_say_handed)


def _close_quietly(device) -> None:
    try:
        device.close()
    except Exception:
        pass


if __name__ == "__main__":
    sys.exit(main())
