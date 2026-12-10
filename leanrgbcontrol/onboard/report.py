"""What a survey run saves: report.txt for a person, report.json as data, res-XXXX.bin per resource read.

report.txt and report.json never hold the contents of a resource: for each read request only
its status and size are kept. The contents exist only in the resource's .bin file. Of any other
reply report.json keeps the first REPLY_BYTES_KEPT bytes and the full size.
"""
import hashlib
import json
from datetime import datetime
from pathlib import Path

from leanrgbcontrol import catalog
from leanrgbcontrol import wire_bragi as wb

PROPERTY_NAMES = {
    wb.PROP_BRIGHTNESS: "brightness",
    wb.PROP_MODE: "mode",
    wb.PROP_PRODUCT_ID: "product id",
    0x13: "firmware version",
    0x14: "bootloader version",
}
_VERSION_PROPERTIES = (0x13, 0x14)
_MODE_NAMES = {wb.MODE_HARDWARE: "hardware", wb.MODE_SOFTWARE: "software"}
REPLY_BYTES_KEPT = 9          # report.json keeps at most this much of any reply
_STATUS_OK = 0
_EXISTING_SHOWN = 36           # existing resources listed in the console summary, six per line


def bin_name(resource: int) -> str:
    return f"res-{resource:04X}.bin"


def write(result, folder: Path, *, lengths: tuple[int, int], product_id: int) -> None:
    """Write report.txt, report.json and one res-XXXX.bin per resource whose contents were read."""
    folder = Path(folder)
    when = datetime.now()
    for info in result.resources:
        if info.data is not None:
            (folder / bin_name(info.resource)).write_bytes(info.data)
    data = _as_data(result, lengths=lengths, product_id=product_id, when=when)
    (folder / "report.json").write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    (folder / "report.txt").write_text(_as_text(result, lengths=lengths, product_id=product_id, when=when),
                                       encoding="utf-8")


# Small helpers

def _label(device: str) -> str:
    product = next((p for p in catalog.PRODUCTS if p.key == device), None)
    return f"{product.label} ({device})" if product else device


def _mode(mode) -> str:
    if mode is None:
        return "unreadable"
    return f"{mode} ({_MODE_NAMES.get(mode, 'unknown')})"


def _reply_hex(reply) -> str | None:
    """The first REPLY_BYTES_KEPT bytes of a reply in hex (its full size is stored beside it)."""
    if reply is None:
        return None
    return bytes(reply[:REPLY_BYTES_KEPT]).hex()


def _version(reply) -> str | None:
    """major.minor.build from reply bytes 3, 4 and 5 to 6 (little-endian)."""
    if wb.reply_status(reply) != _STATUS_OK or len(reply) < 7:
        return None
    return f"{reply[3]}.{reply[4]}.{reply[5] | (reply[6] << 8)}"


def _sha256(info) -> str | None:
    return None if info.data is None else hashlib.sha256(info.data).hexdigest()


def _state(info) -> str:
    if info.unreadable_status is not None:
        return "not readable"
    if info.data is None:
        return "not read"
    if info.copies_differ:
        return "copies differ"
    return "complete" if info.complete else "partial"


def _state_text(info) -> str:
    """The state for a person: a not-readable resource also shows the status that refused it."""
    if info.unreadable_status is not None:
        return f"not readable (status {info.unreadable_status})"
    return _state(info)


def _firmware(result) -> str | None:
    status, reply = result.properties.get(0x13, (None, b""))
    return _version(reply) if status == _STATUS_OK else None


# report.json

def _as_data(result, *, lengths, product_id, when) -> dict:
    return {
        "tool": "leanrgbcontrol.onboard (read only)",
        "stage": result.stage,
        "device": result.device,
        "product_id": f"{product_id:04X}",
        "input_report_length": lengths[0],
        "output_report_length": lengths[1],
        "date": when.isoformat(timespec="seconds"),
        "mode_before": result.mode_before,
        "mode_after": result.mode_after,
        "leave_unanswered": result.leave_unanswered,
        "stopped": result.stopped,
        "passed": result.passed,
        "reply_first_bytes": [f"{byte:02X}" for byte in result.reply_first_bytes],
        "firmware_version": _firmware(result),
        "properties": [
            {"property": f"{prop:02X}", "status": status, "reply": _reply_hex(reply) if reply else None,
             "reply_size": len(reply)}
            for prop, (status, reply) in sorted(result.properties.items())
        ],
        "resources": [
            {
                "resource": f"{info.resource:04X}",
                "open_status": info.open_status,
                "length_reply": _reply_hex(info.length_reply),
                "length_reply_size": None if info.length_reply is None else len(info.length_reply),
                "length": info.length,
                "close_status": info.close_status,
                "control_open_status": info.control_open_status,
                "control_close_status": info.control_close_status,
                "bytes_read": len(info.data or b""),
                "state": _state(info),
                "unreadable_status": info.unreadable_status,
                "complete": info.complete,
                "chunks": [[status, size] for status, size in info.chunks],
                "second_open_status": info.second_open_status,
                "second_close_status": info.second_close_status,
                "sha256": _sha256(info),
                "file": None if info.data is None else bin_name(info.resource),
                "note": info.note,
            }
            for info in result.resources
        ],
    }


# report.txt

def _table(headers: list[str], rows: list[list[str]]) -> list[str]:
    widths = [max(len(row[i]) for row in [headers] + rows) for i in range(len(headers))]
    lines = []
    for row in [headers, ["-" * width for width in widths]] + rows:
        lines.append("  ".join(cell.ljust(width) for cell, width in zip(row, widths)).rstrip())
    return lines


def _header(result, *, lengths, product_id, when) -> list[str]:
    changes_mode = result.stage != "props"
    lines = [
        "Onboard memory survey (this tool only reads)",
        "",
        f"Device:          {_label(result.device)}",
        f"Product id:      {product_id:04X}",
        f"Report lengths:  input {lengths[0]}, output {lengths[1]} (bytes, with the report id)",
        f"Stage:           {result.stage}",
        f"Date and time:   {when:%Y-%m-%d %H:%M:%S}",
    ]
    if changes_mode:
        lines.append(f"Mode before:     {_mode(result.mode_before)}")
        lines.append(f"Mode after:      {_mode(result.mode_after)}")
        if result.leave_unanswered is not None:
            lines.append(f"Leave steps without a reply: {result.leave_unanswered} of 5")
    else:
        lines.append(f"Mode:            {_mode(result.mode_before)}, not changed by this stage")
        lines.append(f"Firmware:        {_firmware(result) or 'not read'}")
        lines.append("Values:          matched to requests by order (a reply does not name its property)")
    if result.reply_first_bytes:
        lines.append(f"Replies begin:   {', '.join(f'{b:02X}' for b in result.reply_first_bytes)}")
    if result.passed is not None:
        lines.append(f"Result:          {'PASSED' if result.passed else 'FAILED'}")
    lines.append(f"Stopped:         {result.stopped or 'no'}")
    return lines


def _property_rows(result) -> list[list[str]]:
    rows = []
    for prop, (status, reply) in sorted(result.properties.items()):
        value = wb.reply_value(reply)
        shown = "" if value is None else f"0x{value:04X} ({value})"
        name = PROPERTY_NAMES.get(prop, "")
        if prop in _VERSION_PROPERTIES and _version(reply):
            name = f"{name} {_version(reply)}"
        rows.append([f"{prop:02X}", "no reply" if status is None else str(status), shown, name])
    return rows


def _resource_rows(result) -> list[list[str]]:
    rows = []
    for info in result.resources:
        length_bytes = "" if info.length_reply is None else bytes(info.length_reply[3:9]).hex(" ").upper()
        rows.append([
            f"{info.resource:04X}",
            _open_text(info),
            length_bytes,
            "" if info.length is None else str(info.length),
            str(len(info.data or b"")),
            _state_text(info),
            _sha256(info) or "",
            "" if info.unreadable_status is not None else info.note,     # the state already says it
        ])
    return rows


def _as_text(result, *, lengths, product_id, when) -> str:
    lines = _header(result, lengths=lengths, product_id=product_id, when=when)
    if result.properties:
        lines += ["", "Properties"]
        lines += _table(["Prop", "Status", "Value", "Name"], _property_rows(result))
    if result.resources:
        lines += ["", "Resources"]
        lines += _table(["Res", "Open", "Length reply 3-8", "Length", "Read", "State", "SHA-256", "Note"],
                        _resource_rows(result))
    return "\n".join(lines) + "\n"


# The console summary

def summary(result, folder: Path, *, lengths: tuple[int, int], product_id: int) -> str:
    """At most about 30 lines for the console: where the files are and what was found."""
    lines = [
        f"Saved in: {folder}",
        f"{result.stage} on {_label(result.device)}, product id {product_id:04X}, "
        f"report lengths in {lengths[0]} / out {lengths[1]}",
    ]
    if result.stage == "props":
        lines.append(f"Mode {_mode(result.mode_before)}, not changed; firmware {_firmware(result) or 'not read'}")
    else:
        lines.append(f"Mode before {_mode(result.mode_before)}, after {_mode(result.mode_after)}")
        if result.leave_unanswered:
            lines.append(f"Leave steps without a reply: {result.leave_unanswered} of 5")
    if result.passed is not None:
        lines.append(f"Result: {'PASSED' if result.passed else 'FAILED'}")
    lines.append(f"Stopped: {result.stopped or 'no'}")
    if result.properties:
        lines.append("Properties by status: " + _counts(
            "no reply" if status is None else f"status {status}" for status, _ in result.properties.values()))
        for prop, name in PROPERTY_NAMES.items():
            status, reply = result.properties.get(prop, (None, b""))
            value = wb.reply_value(reply)
            if value is not None:
                extra = f" = {_version(reply)}" if prop in _VERSION_PROPERTIES and _version(reply) else ""
                lines.append(f"  {prop:02X} {name}: 0x{value:04X} ({value}){extra}")
    if result.resources:
        lines.append("Resources by open status: " + _counts(
            f"status {text}" if text[:1].isdigit() else text for text in map(_open_text, result.resources)))
        existing = [info for info in result.resources if info.open_status == _STATUS_OK]
        if existing:
            lines.append("Resources that exist (number: length, state):")
            shown = [f"{info.resource:04X}: {'?' if info.length is None else info.length}"
                     f"{' ' + _state_text(info) if _state(info) != 'not read' else ''}"
                     for info in existing[:_EXISTING_SHOWN]]
            for start in range(0, len(shown), 6):
                lines.append("  " + "   ".join(shown[start:start + 6]))
            if len(existing) > _EXISTING_SHOWN:
                lines.append(f"  and {len(existing) - _EXISTING_SHOWN} more (see report.txt)")
    return "\n".join(lines)


def _open_text(info) -> str:
    """The open status, or why there is none: never opened, the stage stopped there, or no reply.

    A checked 3 (status 3 twice, then the control resource opened and closed with status 0)
    shows as "3 (checked)".
    """
    if info.open_status is not None:
        if info.open_status == 3 and info.control_open_status == _STATUS_OK \
                and info.control_close_status == _STATUS_OK:
            return "3 (checked)"
        return str(info.open_status)
    if info.note.startswith("skipped"):
        return "skipped"
    if info.note.startswith("stopped"):
        return "stopped"
    return "no reply"


def _counts(labels) -> str:
    counts = {}
    for label in labels:
        counts[label] = counts.get(label, 0) + 1
    return ", ".join(f"{label}: {count}" for label, count in sorted(counts.items()))
