"""Command line of the read-only survey: python -m leanrgbcontrol.onboard <stage> --device k100air|ironclaw.

Start-up checks, in this order, before anything is sent to the device: the arguments; the tray
app's instance name, taken and held for the whole run; the device found exactly once on its
cable interface; its report lengths; the output folder; for probe1, probe2 and read a passed
`known` report for the device, from a run that ended without a stop and in hardware mode. From
before the device is opened until the summary is printed, Ctrl+C only asks the stage to stop.
The tool sets up no logging and does not import the tray app's engine or window.
"""
import argparse
import json
import os
import signal
import sys
import threading
import time
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Callable

from leanrgbcontrol import catalog, hidutil, instance, names
from leanrgbcontrol import wire_bragi as wb
from leanrgbcontrol.onboard import report, stages
from leanrgbcontrol.onboard.guard import LISTED_FILES, MAX_RESOURCE, NEVER_OPEN, GuardedLink
from leanrgbcontrol.onboard.session import Session

EXIT_DONE = 0
EXIT_REFUSED = 2              # refused before anything was sent
EXIT_STOPPED = 3              # stopped early (or `known` failed its test); the device was restored
EXIT_NOT_CONFIRMED = 4        # hardware mode could not be confirmed at the end

KNOWN_FIRST = ("probe1", "probe2", "read")       # stages that need a passed `known` report first
LISTED_FILES_DEVICES = ("k100air",)              # whose directory listed guard.LISTED_FILES

# The resource opened after an open answered status 3 twice, to tell a resource that is not
# there from a stuck device; mouse only (it answers 3 for a missing resource). Inside `known`
# the live colour buffer 01; afterwards the stored key table 02, which `known` read whole.
# Every other device and stage: none, and status 3 twice stops the stage.
CONTROL_RESOURCES = {
    ("ironclaw", "known"): 0x01,
    ("ironclaw", "probe1"): 0x02,
    ("ironclaw", "probe2"): 0x02,
    ("ironclaw", "read"): 0x02,
}

# Whose probes go on when a resource opens but answers its length request with a status other
# than 0 (the mouse's 01 answers 1). Every other device: the probe stops there.
REFUSED_LENGTH_GOES_ON = ("ironclaw",)

DEVICES = ("k100air", "ironclaw")
EXPECTED_LENGTHS = {"k100air": (1025, 1025), "ironclaw": (65, 65)}    # input, output, with the report id
STAGES = {
    "props": "get properties 00 to FF, one request each; the mode is not changed",
    "known": "read resources 22, 01, 2E and 02 and test the lighting resource and the key table",
    "probe1": "open, measure and close resources 0000 to 003F; no contents are read",
    "probe2": "open, measure and close resources 0040 to 00FF; no contents are read",
    "read": "read the resources named by --ids, twice each, and compare the copies",
}


class Refusal(Exception):
    """A start-up check failed; nothing has been sent to the device."""


def take_mutex():
    """Create and keep the tray app's instance name.

    It is made through instance.create_mutex (with its security descriptor), with the name
    read from `names` now. Returns a function that releases it, or None when it exists (a tray
    app runs). Raises Refusal when the name cannot be made; there is no fall-back.
    """
    kind, new = instance.create_mutex(names.INSTANCE_MUTEX)
    if kind == instance.EXISTS:
        return None
    if kind != instance.MADE:
        raise Refusal("the single-instance mutex could not be created")

    def release():
        instance.close(new)
    return release


def on_ctrl_c(set_flag):
    """Let Ctrl+C only call `set_flag` until the returned function restores the previous handler.

    Off the main thread nothing is installed (signal handlers can only be set there).
    """
    if threading.current_thread() is not threading.main_thread():
        return lambda: None
    previous = signal.getsignal(signal.SIGINT)
    signal.signal(signal.SIGINT, lambda signum, frame: set_flag())

    def restore():
        signal.signal(signal.SIGINT, previous if previous is not None else signal.default_int_handler)
    return restore


def default_out(device: str, stage: str) -> Path:
    """%LOCALAPPDATA%\\LeanRGBControl\\onboard\\<device>-<YYYYMMDD>-<HHMMSS>-<stage>"""
    base = os.environ.get("LOCALAPPDATA")
    if not base:
        raise Refusal("LOCALAPPDATA is not set; name a folder with --out")
    return Path(base) / names.APP_NAME / "onboard" / f"{device}-{datetime.now():%Y%m%d-%H%M%S}-{stage}"


@dataclass
class Deps:
    """Everything outside the tool; tests replace these."""
    find: Callable = lambda *args, **kwargs: hidutil.find(*args, **kwargs)
    report_lengths: Callable = lambda path: hidutil.report_lengths(path)
    open_path: Callable = lambda path: hidutil.open_path(path)
    take_mutex: Callable = take_mutex
    default_out: Callable = default_out
    clock: Callable = time.monotonic
    sleep: Callable = time.sleep
    on_ctrl_c: Callable = on_ctrl_c


# Arguments

def _ids(text: str) -> list[int]:
    numbers = []
    for part in text.split(","):
        try:
            number = int(part.strip(), 16)
        except ValueError:
            raise argparse.ArgumentTypeError(f"{part.strip()!r} is not a hex resource number") from None
        if not (0 <= number <= MAX_RESOURCE or number in LISTED_FILES):
            raise argparse.ArgumentTypeError(f"{part.strip()} is outside 0000 to {MAX_RESOURCE:04X} "
                                             f"and not one of the listed files {_listed_text()}")
        if number in NEVER_OPEN:
            raise argparse.ArgumentTypeError(f"{number:04X} is on the never-open list")
        numbers.append(number)
    return numbers


def _listed_text() -> str:
    return ", ".join(f"{number:04X}" for number in sorted(LISTED_FILES))


def _parser() -> argparse.ArgumentParser:
    stage_lines = "\n".join(f"  {name:<7} {text}" for name, text in STAGES.items())
    parser = argparse.ArgumentParser(
        prog="python -m leanrgbcontrol.onboard",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        description=(
            "Survey what a keyboard or mouse connected by cable holds in its own memory.\n"
            "This tool only reads: it never writes to the device's memory. It sends only\n"
            "property reads, pings, mode switches and the open, length, read and close\n"
            "requests of a resource; a guard refuses every other packet.\n"
            "Quit the tray app first. The device is left in hardware mode at the end."
        ),
        epilog=(
            f"stages:\n{stage_lines}\n\n"
            "exit codes: 0 done; 2 refused before anything was sent; 3 stopped early\n"
            "(or `known` failed its test), device restored; 4 hardware mode not confirmed."
        ),
    )
    parser.add_argument("stage", choices=list(STAGES), help="one of: " + ", ".join(STAGES))
    parser.add_argument("--device", required=True, choices=DEVICES, help="the device, connected by cable")
    parser.add_argument("--ids", type=_ids, metavar="HEX,HEX",
                        help=f"read only: resource numbers in hex, at most {MAX_RESOURCE:04X}; "
                             f"for k100air also the listed files {_listed_text()}")
    parser.add_argument("--out", metavar="FOLDER",
                        help="where to save (default %%LOCALAPPDATA%%\\" + names.APP_NAME + r"\onboard\...); "
                             "not inside a git repository")
    return parser


def _parse(argv):
    parser = _parser()
    args = parser.parse_args(argv)
    if args.stage == "read" and args.ids is None:
        parser.error("the read stage needs --ids")
    if args.stage != "read" and args.ids is not None:
        parser.error("--ids is for the read stage only")
    above = [number for number in args.ids or [] if number > MAX_RESOURCE]
    if above and args.device not in LISTED_FILES_DEVICES:
        parser.error(f"{above[0]:04X}: numbers above {MAX_RESOURCE:04X} are allowed only for "
                     f"{', '.join(LISTED_FILES_DEVICES)}")
    return args


# Start-up checks

def _find_device(product, deps) -> tuple[bytes, int]:
    matches = []
    try:
        for pid in product.cable_ids:
            for entry in deps.find(catalog.VENDOR_ID, pid, interface=product.interface,
                                   usage_page=product.usage_page, usage=product.usage):
                matches.append((entry["path"], pid))
    except OSError as exc:
        raise Refusal(f"the USB devices could not be listed ({exc})") from None
    if not matches:
        raise Refusal(f"{product.label} is not connected by cable")
    if len(matches) > 1:
        raise Refusal(f"{product.label} was found more than once")
    return matches[0]


def _check_lengths(device: str, stage: str, path, deps) -> tuple[int, int]:
    try:
        in_len, out_len = deps.report_lengths(path)
    except OSError as exc:
        raise Refusal(f"the report lengths could not be read ({exc})") from None
    if not in_len or not out_len:
        raise Refusal(f"the report lengths read as input {in_len}, output {out_len}")
    expected = EXPECTED_LENGTHS[device]
    if stage != "props" and (in_len, out_len) != expected:
        raise Refusal(f"report lengths found: input {in_len}, output {out_len}; this stage needs "
                      f"input {expected[0]}, output {expected[1]}")
    return in_len, out_len


def _check_folder(args, deps) -> Path:
    folder = Path(args.out) if args.out else deps.default_out(args.device, args.stage)
    folder = folder.resolve()
    for place in (folder, *folder.parents):
        if os.path.lexists(place / ".git"):
            raise Refusal(f"{folder} is inside a git repository ({place}); choose a folder outside it")
    if folder.exists() and (not folder.is_dir() or any(folder.iterdir())):
        raise Refusal(f"{folder} already exists and is not an empty folder")
    return folder


def _check_known_first(args, folder: Path) -> None:
    """probe1, probe2 and read need a passed `known` report for the device beside `folder`.

    The report counts only when the run also ended without a stop (`stopped` present and null)
    and left the device in hardware mode (`mode_after` present and 1). Looks only at
    `<sub-folder>/report.json` in the folder the stage folders are created in.
    """
    if args.stage not in KNOWN_FIRST:
        return
    try:
        subfolders = [place for place in folder.parent.iterdir() if place.is_dir()]
    except OSError:
        subfolders = []
    for place in subfolders:
        candidate = place / "report.json"
        if not candidate.is_file():
            continue
        try:
            earlier = json.loads(candidate.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if (isinstance(earlier, dict) and earlier.get("stage") == "known"
                and earlier.get("device") == args.device and earlier.get("passed") is True
                and "stopped" in earlier and earlier["stopped"] is None
                and earlier.get("mode_after") == wb.MODE_HARDWARE):
            return
    raise Refusal("run the known stage for this device first; it has to pass, without a stop, "
                  "and leave the device in hardware mode")


# The run

def _run_stage(args, session, deps):
    if args.stage == "props":
        return stages.run_props(session, clock=deps.clock)
    if args.stage == "known":
        return stages.run_known(session, args.device, clock=deps.clock)
    goes_on = args.device in REFUSED_LENGTH_GOES_ON
    if args.stage == "probe1":
        return stages.run_probe(session, 0x00, 0x3F, sleep=deps.sleep, clock=deps.clock,
                                refused_length_goes_on=goes_on)
    if args.stage == "probe2":
        return stages.run_probe(session, 0x40, 0xFF, sleep=deps.sleep, clock=deps.clock,
                                refused_length_goes_on=goes_on)
    return stages.run_read(session, args.ids, clock=deps.clock)


def exit_code(result) -> int:
    left_software_mode = result.leave_unanswered is not None     # the leave sequence ran
    if left_software_mode and result.mode_after != wb.MODE_HARDWARE:
        return EXIT_NOT_CONFIRMED
    if result.stopped or result.passed is False:
        return EXIT_STOPPED
    return EXIT_DONE


def _refused(message: str) -> int:
    print(f"Refused, nothing was sent to the device: {message}", file=sys.stderr)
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
            product = next(p for p in catalog.PRODUCTS if p.key == args.device)
            path, product_id = _find_device(product, deps)
            lengths = _check_lengths(args.device, args.stage, path, deps)
            folder = _check_folder(args, deps)
            _check_known_first(args, folder)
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


def _run(args, deps, product, path, product_id, lengths, folder, stop_asked) -> int:
    """Open the device, run the stage, close the device, write the report, print the summary."""
    try:
        device = deps.open_path(path)
    except OSError as exc:
        return _refused(f"{product.label} could not be opened ({exc})")
    try:
        try:
            folder.mkdir(parents=True, exist_ok=True)
            link = GuardedLink(device, in_len=lengths[0], out_len=lengths[1])
            session = Session(link, clock=deps.clock, interrupted=stop_asked.is_set,
                              control=CONTROL_RESOURCES.get((args.device, args.stage)))
        except OSError as exc:
            return _refused(f"{folder} could not be created ({exc})")
        except Exception as exc:
            return _refused(f"internal error: {type(exc).__name__}")
        print(f"{args.stage} on {product.label}: running (Ctrl+C stops it and restores the device)")
        result = _run_stage(args, session, deps)
        result.stage, result.device = args.stage, args.device
    finally:
        _close_quietly(device)

    code = exit_code(result)
    try:
        report.write(result, folder, lengths=lengths, product_id=product_id)
    except Exception as exc:
        print(f"the report could not be written: {type(exc).__name__}", file=sys.stderr)
        code = max(code, EXIT_STOPPED)
    try:
        print(report.summary(result, folder, lengths=lengths, product_id=product_id))
    except Exception as exc:                      # the device is restored and the report written
        print(f"the summary could not be shown: {type(exc).__name__}; the report files hold the result",
              file=sys.stderr)
    return code


def _close_quietly(device) -> None:
    try:
        device.close()
    except Exception:
        pass


if __name__ == "__main__":
    sys.exit(main())
