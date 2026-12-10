"""The five survey stages: what each one sends, its stop rules and its pass/fail test.

A stage that opens resources enters software mode through the session (which reads the mode
first; when that read fails nothing else is sent) and from then on always runs the leave
sequence: after success, a stop rule, an error from the link, a refused packet, a request to
stop (Ctrl+C) and a defect in the tool alike. Nothing here writes to the device except
through the session, and nothing here logs.
"""
import time
from dataclasses import dataclass, field

from leanrgbcontrol import wire_bragi as wb
from leanrgbcontrol.link import LinkError
from leanrgbcontrol.onboard.guard import MAX_RESOURCE, NEVER_OPEN, Refused
from leanrgbcontrol.onboard.session import ModeUnreadable, ResourceInfo, Stop

STAGE_LIMIT_S = 600
PROBE_PAUSE_S = 0.1
KNOWN_RESOURCES = (0x22, 0x01, 0x2E, 0x02)
KNOWN_LIMIT = 64 * 1024
READ_LIMIT = 1024 * 1024
RUN_LIMIT = 8 * 1024 * 1024
# The lighting resource `known` tests, and the app's colour buffer length for it. None: the
# resource must open, its length is not judged (the mouse opens 01 but answers the length
# request with status 1; seen 2026-12-10).
EXPECTED_LIGHTING = {"k100air": (0x22, 413), "ironclaw": (0x01, None)}
LIGHTING_EXTRA_BYTES = 1        # the device may announce one byte more than the app's buffer (414 seen)
KEY_TABLE = 0x02                # the key-assignment table; `known` needs it read whole
PROPS_MISSING_IN_A_ROW = 2      # property reads in a row without a reply that stop `props`

INTERRUPTED = "interrupted"
_STATUS_OK = 0
_STATUS_BUSY = 3
_OPEN_STATUSES_THAT_GO_ON = (0, 1, 6)      # 0 exists; 1 and 6 do not exist


@dataclass
class StageResult:
    stage: str
    device: str
    mode_before: int | None = None
    mode_after: int | None = None
    properties: dict = field(default_factory=dict)   # prop -> (status or None, raw reply bytes); props stage only
    resources: list = field(default_factory=list)    # ResourceInfo, in the order handled
    stopped: str | None = None                       # the stop reason, or None
    passed: bool | None = None                       # `known` only: the pass/fail test; None for other stages
    reply_first_bytes: list = field(default_factory=list)   # first bytes of the replies accepted (08 or 00)
    leave_unanswered: int | None = None              # leave steps without a usable reply; None: no leave


def _name(resource: int) -> str:
    return f"resource {resource:04X}"


def _reason(exc: BaseException, current: int | None) -> str:
    where = "" if current is None else f" at {_name(current)}"
    if isinstance(exc, KeyboardInterrupt) or (isinstance(exc, Stop) and str(exc) == INTERRUPTED):
        return INTERRUPTED
    if isinstance(exc, Stop):
        return str(exc) if current is None or _name(current) in str(exc) else f"{_name(current)}: {exc}"
    if isinstance(exc, Refused):
        return f"a packet was refused by the guard{where} ({exc})"
    return f"the link to the device failed{where} ({exc})"


_CAUGHT = (Stop, Refused, LinkError, OSError, KeyboardInterrupt)


class _Run:
    """Holds a stage's result and the resource being handled, for the stop reason."""

    def __init__(self, session, stage: str, device: str, clock):
        self.session = session
        self.result = StageResult(stage, device)
        self.current = None
        self._clock = clock
        self._start = clock()

    def check_time(self, what: str) -> None:
        if self._clock() - self._start >= STAGE_LIMIT_S:
            raise Stop(f"the 10 minutes a stage may take have passed; stopped before {what}")

    def in_software_mode(self, body) -> StageResult:
        """Enter software mode, run `body`, and leave again on every path once enter() has begun.

        The only path without leave: the mode read at the very start got no usable reply, so
        nothing else was sent.
        """
        session, result = self.session, self.result
        must_leave = True
        try:
            try:
                result.mode_before = session.enter()
            except ModeUnreadable as exc:
                must_leave = False
                result.stopped = str(exc)
                return self._finish()
            body()
        except _CAUGHT as exc:
            result.stopped = _reason(exc, self.current)
        except Exception as exc:
            result.stopped = f"internal error: {type(exc).__name__}"
        finally:
            if must_leave:
                result.mode_after = session.leave()
                result.leave_unanswered = session.leave_unanswered
                result.mode_before = session.mode_at_start
        return self._finish()

    def _finish(self) -> StageResult:
        self.result.reply_first_bytes = sorted(self.session.reply_first_bytes)
        return self.result


def run_props(session, *, clock=time.monotonic) -> StageResult:
    """Get property 00 to FF, one request each. The mode is not changed.

    Two reads in a row without a reply stop the stage; a single one is recorded.
    """
    run = _Run(session, "props", "", clock)
    result = run.result
    missing = 0
    try:
        for prop in range(0x100):
            run.check_time(f"property {prop:02X}")
            result.properties[prop] = session.get_property(prop)
            missing = missing + 1 if result.properties[prop][0] is None else 0
            if missing >= PROPS_MISSING_IN_A_ROW:
                raise Stop(f"property {prop:02X}: no reply to {missing} property reads in a row")
    except _CAUGHT as exc:
        result.stopped = _reason(exc, None)
    except Exception as exc:
        result.stopped = f"internal error: {type(exc).__name__}"
    _, mode_reply = result.properties.get(wb.PROP_MODE, (None, b""))
    result.mode_before = wb.reply_value(mode_reply)
    return run._finish()


def run_known(session, device: str, *, clock=time.monotonic) -> StageResult:
    """Open, measure and read 22, 01, 2E and 02 (64 KiB limit each); test the lighting resource."""
    run = _Run(session, "known", device, clock)

    def body():
        for resource in KNOWN_RESOURCES:
            run.check_time(_name(resource))
            run.current = resource
            session.before_resource()
            run.result.resources.append(_visit(run, resource, lambda: session.read(resource, KNOWN_LIMIT)))
            run.current = None

    result = run.in_software_mode(body)
    result.passed = _known_passes(result.resources, device)
    return result


def _known_passes(resources: list, device: str) -> bool:
    """The key table 02 read whole, and the lighting resource opened (with status 0, and with the
    colour buffer's length where one is named).

    The lighting resource may announce the app's buffer length or LIGHTING_EXTRA_BYTES more;
    whether it can be read, and what it holds, play no part. Where EXPECTED_LIGHTING names no
    length (the mouse), the resource only has to open with status 0.
    """
    by_number = {info.resource: info for info in resources}
    table = by_number.get(KEY_TABLE)
    table_whole = (table is not None and table.length is not None and table.length >= 1
                   and table.data is not None and len(table.data) == table.length)
    number, length = EXPECTED_LIGHTING[device]
    lighting = by_number.get(number)
    lighting_ok = lighting is not None and lighting.open_status == _STATUS_OK
    if lighting_ok and length is not None:
        lighting_ok = lighting.length is not None and length <= lighting.length <= length + LIGHTING_EXTRA_BYTES
    return table_whole and lighting_ok


def _visit(run, resource: int, action) -> ResourceInfo:
    """Run `action()` (a probe or read of `resource`); a stop inside it is recorded for the resource.

    The record is the one the session was filling, with what it holds so far (an open status,
    bytes read before the stop), when the session began one for `resource` during this call;
    else an empty one. Its note begins with "stopped: " and the reason.
    """
    before = run.session.last_visit
    try:
        return action()
    except _CAUGHT as exc:
        info = run.session.last_visit
        if info is None or info is before or info.resource != resource:
            info = ResourceInfo(resource)
        info.note = _joined(f"stopped: {_reason(exc, None)}", info.note)
        run.result.resources.append(info)
        raise


def run_probe(session, first: int, last: int, *, sleep=time.sleep, clock=time.monotonic,
              refused_length_goes_on: bool = False) -> StageResult:
    """For each number from `first` to `last`: open, length, close. Nothing is read.

    With `refused_length_goes_on` (the mouse), a resource that opens and closes with status 0
    but answers its length request with another status is recorded and the stage goes on.
    """
    stage = {(0x00, 0x3F): "probe1", (0x40, 0xFF): "probe2"}.get((first, last), "probe")
    run = _Run(session, stage, "", clock)

    def body():
        probed_before = False
        for resource in range(first, last + 1):
            if resource > MAX_RESOURCE or resource in NEVER_OPEN:
                run.result.resources.append(ResourceInfo(resource, note="skipped: never opened"))
                continue
            if probed_before:
                sleep(PROBE_PAUSE_S)
            run.check_time(_name(resource))
            run.current = resource
            session.before_resource()
            info = _visit(run, resource, lambda: session.probe(resource))
            run.result.resources.append(info)
            probed_before = True
            reason = _stop_reason(info, checked_three_goes_on=True,
                                  refused_length_goes_on=refused_length_goes_on)
            if reason is not None:
                raise Stop(f"{_name(resource)}: {reason}")
            run.current = None

    return run.in_software_mode(body)


def _is_checked_three(info: ResourceInfo) -> bool:
    """Status 3 twice, then the control resource opened and closed with status 0: taken as not there."""
    return info.open_status == _STATUS_BUSY and info.control_open_status == _STATUS_OK \
        and info.control_close_status == _STATUS_OK


def _stop_reason(info: ResourceInfo, *, checked_three_goes_on: bool = False,
                 refused_length_goes_on: bool = False) -> str | None:
    """Why a probe or read stage must stop after this resource, or None.

    A checked 3 lets the stage go on only when `checked_three_goes_on` (the probes); `read`
    needs every resource it was given to open. A length request answered with a status other
    than 0 lets the stage go on only when `refused_length_goes_on` (the mouse's probes; its
    resource 01 opens but answers the length request with status 1, seen 2026-12-10); the
    close after it is still judged, and a length request without a reply always stops.
    """
    if _is_checked_three(info):
        return None if checked_three_goes_on else (
            "the open was answered with status 3 twice; the control resource opened, "
            "but read needs every named resource to open")
    if info.open_status is None:
        return "no reply to the open"
    if info.open_status not in _OPEN_STATUSES_THAT_GO_ON:
        return f"the open was answered with status {info.open_status}"
    if info.open_status == _STATUS_OK:
        if info.length_reply is None:
            return "no reply to the length request"
        status = wb.reply_status(info.length_reply)
        if status != _STATUS_OK and not refused_length_goes_on:
            return f"the length request was answered with status {status}"
        if info.data is not None and not info.complete:
            return info.note or "partial read"
        if info.close_status is None:                    # a close after a failed open is not judged
            return "no reply to the close"
        if info.close_status != _STATUS_OK:
            return f"the close was answered with status {info.close_status}"
    return None


def run_read(session, ids: list[int], *, clock=time.monotonic) -> StageResult:
    """Read each resource twice and compare the copies; 1 MiB per resource, 8 MiB per run."""
    run = _Run(session, "read", "", clock)

    def body():
        total = 0                                      # every byte read in this run, second copies included
        for resource in ids:
            if total >= RUN_LIMIT:
                raise Stop(f"the limit of {RUN_LIMIT} bytes read in one run was reached; "
                           f"stopped before {_name(resource)}")
            run.check_time(_name(resource))
            run.current = resource
            session.before_resource()
            limit = min(READ_LIMIT, RUN_LIMIT - total)
            try:
                info = _visit(run, resource, lambda: session.read(resource, limit))
            except _CAUGHT:
                _first_copy_stopped(resource)
                raise
            run.result.resources.append(info)
            total += len(info.data or b"")
            reason = _stop_reason(info)
            if reason is not None:
                raise Stop(f"{_name(resource)}: {reason}")
            if info.data is not None:
                total += _second_copy(info, total)
            run.current = None

    def _first_copy_stopped(resource: int) -> None:
        """A stop after the first copy was read whole (at its last close): say no second copy was read."""
        info = run.result.resources[-1] if run.result.resources else None
        if info is not None and info.resource == resource and info.data is not None and info.complete:
            info.note = _joined(info.note, "second copy not read")

    def _second_copy(info: ResourceInfo, total: int) -> int:
        """Read `info.resource` again and compare; returns the bytes read."""
        resource, first_note = info.resource, info.note
        info.note = _joined(first_note, "second copy not read")        # in case the stage stops here
        left = RUN_LIMIT - total
        if left < len(info.data):
            raise Stop(f"the limit of {RUN_LIMIT} bytes read in one run leaves {left} bytes, too few "
                       f"for the second copy of {_name(resource)}")
        run.check_time(f"the second copy of {_name(resource)}")
        session.before_resource()
        second = session.read(resource, min(READ_LIMIT, left))
        info.second_open_status, info.second_close_status = second.open_status, second.close_status
        if second.open_status not in (_STATUS_OK, None):        # the first copy opened; this one did not
            info.note = _joined(first_note, "second copy not read")
            raise Stop(f"{_name(resource)}, second copy: the open was answered with status "
                       f"{second.open_status} while the first copy opened")
        info.note = first_note
        if second.unreadable_status is not None:       # no comparison happened: the first copy is kept, partial
            refused = f"not readable (status {second.unreadable_status})"
            info.complete = False
            info.note = _joined(first_note, f"second copy {refused}")
            raise Stop(f"{_name(resource)}, second copy: {refused}")
        reason = _stop_reason(second)
        if reason is not None:
            info.note = _joined(first_note, "second copy not complete")
            raise Stop(f"{_name(resource)}, second copy: {reason}")
        if second.data != info.data:
            info.complete = False
            info.copies_differ = True
            info.note = _joined(info.note, "the two copies differ; the first is kept")
        return len(second.data or b"")

    return run.in_software_mode(body)


def _joined(first: str, second: str) -> str:
    return "; ".join(part for part in (first, second) if part)
