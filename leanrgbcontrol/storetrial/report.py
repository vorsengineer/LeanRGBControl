"""What a store trial run saves: report.txt for a person, report.json as data, and the .bin copies.

report.txt and report.json never hold the contents of a file or the bytes sent: for each file
read only statuses, lengths, SHA-256 and what kind of content it is; of any reply at most the
first REPLY_BYTES_KEPT bytes. The contents exist only in the .bin files:

- check: res-6D61.bin and res-6D62.bin, the first copy of each read;
- store and restore: before-6D62.bin (saved during the run by `save_before`, before any write)
  and after-6D62.bin, the first copy of the read-back.
"""
import hashlib
import json
from datetime import datetime
from pathlib import Path

from leanrgbcontrol import wire_bragi as wb
from leanrgbcontrol.storetrial import images, steps

BEFORE_NAME = "before-6D62.bin"
AFTER_NAME = "after-6D62.bin"
REPLY_BYTES_KEPT = 9          # report.json keeps at most this much of any reply
WAIT_LINE = "Wait at least 30 seconds before unplugging the keyboard or switching it off."
NOTHING_WRITTEN = "Nothing was written to the keyboard's memory."
NEXT_STEP = {                 # the summary's closing line for every outcome but "stored and verified"
    steps.STORED_UNCONFIRMED: "The file holds what was sent, but the write was not confirmed (exit 5). "
                              "Run check before going on.",
    steps.REFUSED: "The keyboard refused the write; the file is as it was (exit 5).",
    steps.NOT_STORED: "The write changed nothing; the file is as it was (exit 5).",
    steps.CHANGED: "The file now holds something else than was sent (exit 5). Do not switch the keyboard off; "
                   "decide about restore.",
    steps.NOT_VERIFIED: "What the file holds now is not known (exit 5). Run check.",
}
_READ_BACK_PREFIX = "read-back: "
_LABEL = "K100 RGB AIR"
_MODE_NAMES = {wb.MODE_HARDWARE: "hardware", wb.MODE_SOFTWARE: "software"}
_STATUS_OK = 0
_PARTS = (("layers", "6D61"), ("before", "6D62 before"), ("after", "6D62 after"))


def bin_name(resource: int) -> str:
    return f"res-{resource:04X}.bin"


def save_before(folder: Path, data: bytes) -> None:
    """Write BEFORE_NAME and read it back; OSError when what is on disk differs."""
    path = Path(folder) / BEFORE_NAME
    path.write_bytes(data)
    if path.read_bytes() != data:
        raise OSError(f"{BEFORE_NAME} does not read back as written")


def write(result, folder: Path, *, lengths: tuple[int, int], product_id: int) -> None:
    """Write report.txt, report.json and the .bin copies this command keeps."""
    folder = Path(folder)
    when = datetime.now()
    if result.command == "check":
        for copies in (result.layers, result.before):
            data = _first_data(copies)
            if data is not None:
                (folder / bin_name(copies.resource)).write_bytes(data)
    else:
        data = _first_data(result.after)
        if data is not None:
            (folder / AFTER_NAME).write_bytes(data)
    content = _as_data(result, lengths=lengths, product_id=product_id, when=when)
    (folder / "report.json").write_text(json.dumps(content, indent=2) + "\n", encoding="utf-8")
    (folder / "report.txt").write_text(_as_text(result, lengths=lengths, product_id=product_id, when=when),
                                       encoding="utf-8")


# Small helpers

def _first_data(copies) -> bytes | None:
    if copies is None or copies.first is None:
        return None
    return copies.first.data


def _reply_hex(reply) -> str | None:
    if not reply:
        return None
    return bytes(reply[:REPLY_BYTES_KEPT]).hex()


def _sha256(data) -> str | None:
    return None if data is None else hashlib.sha256(data).hexdigest()


def _colour(rgb) -> str | None:
    return None if rgb is None else "".join(f"{value:02X}" for value in rgb)


def _firmware(reply) -> str | None:
    """major.minor.build from reply bytes 3, 4 and 5 to 6 (low byte first)."""
    if not reply or len(reply) < 7 or wb.reply_status(reply) != _STATUS_OK:
        return None
    return f"{reply[3]}.{reply[4]}.{reply[5] | (reply[6] << 8)}"


def _mode(mode, *, read: bool = True) -> str:
    """The mode as read; "not read" when it was never asked, "unreadable" when no usable reply came."""
    if not read:
        return "not read"
    if mode is None:
        return "unreadable"
    return f"{mode} ({_MODE_NAMES.get(mode, 'unknown')})"


def _modes(result) -> tuple[str, str]:
    """(mode before, mode after) as text. Before the firmware check passed nothing was asked;
    the mode after is asked only by the leave sequence."""
    reply = result.firmware_reply
    firmware_passed = (bool(reply) and len(reply) >= 7 and wb.reply_status(reply) == _STATUS_OK
                       and bytes(reply[3:7]) == steps.FIRMWARE_VALUE)
    return (_mode(result.mode_before, read=firmware_passed),
            _mode(result.mode_after, read=result.leave_unanswered is not None))


def _kind(copies) -> str | None:
    """What the first copy holds: for 6D61 expected/changed; for 6D62 factory, static RRGGBB, unknown."""
    data = _first_data(copies)
    if data is None:
        return None
    if copies.resource == images.FILE_LAYERS:
        return "expected" if data == images.LAYER_LIST else "changed"
    kind, rgb = images.classify(data)
    return f"static {_colour(rgb)}" if kind == "static" else kind


def _kind_text(copies) -> str:
    kind = _kind(copies)
    if kind is None:
        return "no content read"
    if kind.startswith("static"):
        return f"static colour {kind.split()[1]}"
    return {"unknown": "unknown content", "expected": "the expected layer list",
            "changed": "not the expected layer list"}.get(kind, kind)


def _copies_text(copies) -> str:
    """How the two copies went: equal, differ, incomplete, not readable, not read."""
    if copies.data is not None:
        return "both copies complete and equal"
    for which in ("first", "second"):
        info = getattr(copies, which)
        if info is None:
            return f"{which} copy not read"
        if info.open_status != _STATUS_OK:
            return f"{which} copy: open {'no reply' if info.open_status is None else f'status {info.open_status}'}"
        if info.unreadable_status is not None:
            return f"{which} copy not readable (status {info.unreadable_status})"
        if not info.complete:
            return f"{which} copy incomplete"
    return "the two copies differ"


def _copies_note(result, part: str, copies) -> str:
    """`_copies_text`, and for a read-back whose two equal copies still left the outcome
    "not verified" (a later request got no reply), why it stopped."""
    text = _copies_text(copies)
    if part == "after" and copies.data is not None and result.outcome == steps.NOT_VERIFIED:
        reason = result.stopped or "no reason recorded"
        if reason.startswith(_READ_BACK_PREFIX):
            reason = reason[len(_READ_BACK_PREFIX):]
        text += f"; read-back stopped: {reason}"
    return text


def _write_text(result) -> str:
    if not result.write_handed:
        return "not sent"
    status = "no reply" if result.write_status is None else f"status {result.write_status}"
    return f"handed to the keyboard; {status}"


def _outcome_text(result) -> str:
    outcome = result.outcome or steps.NOT_VERIFIED
    return f"{outcome}: run check" if outcome == steps.NOT_VERIFIED else outcome


def _mode_not_confirmed(result) -> bool:
    return result.leave_unanswered is not None and result.mode_after != wb.MODE_HARDWARE


# report.json

def _copy_data(info) -> dict | None:
    if info is None:
        return None
    return {
        "open_status": info.open_status,
        "length_reply": _reply_hex(info.length_reply),
        "length": info.length,
        "bytes_read": len(info.data or b""),
        "complete": info.complete,
        "unreadable_status": info.unreadable_status,
        "note": info.note,
        "close_status": info.close_status,
    }


def _file_data(copies) -> dict | None:
    if copies is None:
        return None
    first = _first_data(copies)
    return {
        "resource": f"{copies.resource:04X}",
        "copies": [_copy_data(copies.first), _copy_data(copies.second)],
        "copies_equal": copies.data is not None,          # both complete and equal
        "sha256": _sha256(first),
        "kind": _kind(copies),
    }


def _as_data(result, *, lengths, product_id, when) -> dict:
    return {
        "tool": "leanrgbcontrol.storetrial",
        "command": result.command,
        "colour": _colour(result.colour),
        "when": when.isoformat(timespec="seconds"),
        "product_id": f"{product_id:04X}",
        "lengths": list(lengths),
        "firmware": _firmware(result.firmware_reply),
        "firmware_reply": _reply_hex(result.firmware_reply),
        "mode_before": result.mode_before,
        "mode_after": result.mode_after,
        "leave_unanswered": result.leave_unanswered,
        "stopped": result.stopped,
        "already_equal": result.already_equal,
        "write_length_reply": _reply_hex(result.effect_length_reply),
        "write_handed": result.write_handed,
        "write_status": result.write_status,
        "outcome": result.outcome,
        "layers": _file_data(result.layers),
        "before": _file_data(result.before),
        "after": _file_data(result.after),
        "sent_sha256": _sha256(result.sent),
        "reply_first_bytes": [f"{byte:02X}" for byte in result.reply_first_bytes],
    }


# report.txt

def _table(headers: list[str], rows: list[list[str]]) -> list[str]:
    widths = [max(len(row[i]) for row in [headers] + rows) for i in range(len(headers))]
    return ["  ".join(cell.ljust(width) for cell, width in zip(row, widths)).rstrip()
            for row in [headers, ["-" * width for width in widths]] + rows]


def _number(value) -> str:
    return "no reply" if value is None else str(value)


def _copy_rows(result) -> list[list[str]]:
    rows = []
    for part, _ in _PARTS:
        copies = getattr(result, part)
        if copies is None:
            continue
        for which in ("first", "second"):
            info = getattr(copies, which)
            if info is None:
                continue
            length_bytes = "" if info.length_reply is None else bytes(info.length_reply[3:9]).hex(" ").upper()
            rows.append([part, f"{copies.resource:04X}", which, _number(info.open_status), length_bytes,
                         "" if info.length is None else str(info.length), str(len(info.data or b"")),
                         "yes" if info.complete else "no",
                         "" if info.open_status != _STATUS_OK else _number(info.close_status), info.note])
    return rows


def _as_text(result, *, lengths, product_id, when) -> str:
    mode_before, mode_after = _modes(result)
    lines = [
        "K100 RGB AIR store trial",
        "",
        f"Command:         {result.command}"
        + (f" --colour {_colour(result.colour)}" if result.colour is not None else ""),
        f"Product id:      {product_id:04X}",
        f"Report lengths:  input {lengths[0]}, output {lengths[1]} (bytes, with the report id)",
        f"Date and time:   {when:%Y-%m-%d %H:%M:%S}",
        f"Firmware:        {_firmware(result.firmware_reply) or 'not confirmed'}",
        f"Mode before:     {mode_before}",
        f"Mode after:      {mode_after}",
    ]
    if result.leave_unanswered is not None:
        lines.append(f"Leave steps without a reply: {result.leave_unanswered} of 5")
    if _mode_not_confirmed(result):
        lines.append("Hardware mode could not be confirmed at the end.")
    lines.append(f"Stopped:         {result.stopped or 'no'}")
    for part, title in _PARTS:
        copies = getattr(result, part)
        if copies is not None:
            lines.append(f"{title + ':':<16} {_kind_text(copies)}; {_copies_note(result, part, copies)}; "
                         f"SHA-256 {_sha256(_first_data(copies)) or 'none'}")
    if result.command != "check":
        lines.append(f"To write:        SHA-256 {_sha256(result.sent) or 'none'}")
        lines.extend(_write_lines(result, 16))
    rows = _copy_rows(result)
    if rows:
        lines += ["", "File reads"]
        lines += _table(["Part", "File", "Copy", "Open", "Length reply 3-8", "Length", "Read", "Complete",
                         "Close", "Note"], rows)
    return "\n".join(lines) + "\n"


def _write_lines(result, width: int) -> list[str]:
    """The write and its outcome, as report.txt and the summary both state them."""
    if result.already_equal:
        return [f"6D62 already holds what {result.command} would write: nothing needed writing.",
                NOTHING_WRITTEN]
    if not result.write_handed:
        return [f"{'Write:':<{width}} {_write_text(result)}", NOTHING_WRITTEN]
    return [f"{'Write:':<{width}} {_write_text(result)}",
            f"{'Outcome:':<{width}} {_outcome_text(result)}",
            WAIT_LINE]


# The console summary

def summary(result, folder: Path, *, saved: bool = True) -> str:
    """A few lines for the console: where the files are, what was found and what was written.

    `saved` False: write() failed, so the first line says what may be missing from `folder`.
    """
    if saved:
        lines = [f"Saved in: {folder}"]
    else:
        lines = [f"The report could not be written: report.txt, report.json and the .bin copies "
                 f"may be missing from {folder}"]
    head = f"{result.command}" + (f" {_colour(result.colour)}" if result.colour is not None else "")
    lines.append(f"{head} on {_LABEL}, firmware {_firmware(result.firmware_reply) or 'not confirmed'}")
    mode_before, mode_after = _modes(result)
    lines.append(f"Mode before {mode_before}, after {mode_after}")
    if _mode_not_confirmed(result):
        lines.append("Hardware mode could not be confirmed at the end.")
    for part, title in _PARTS:
        copies = getattr(result, part)
        if copies is not None:
            lines.append(f"{title}: {_kind_text(copies)} ({_copies_note(result, part, copies)})")
    if result.stopped:
        lines.append(f"Stopped: {result.stopped}")
    if result.command == "check":
        lines.append("check only reads. " + NOTHING_WRITTEN)
    else:
        lines.extend(_write_lines(result, 0))
        if result.write_handed and not result.already_equal:
            next_step = NEXT_STEP.get(result.outcome or steps.NOT_VERIFIED)
            if next_step is not None:
                lines.append(next_step)
    return "\n".join(lines)
