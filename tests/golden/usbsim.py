"""HID-level USB simulator for tests.

Replaces `hid.enumerate`, `hidutil.open_path` and `hidutil.report_lengths` with a fake world of
devices. It knows nothing about the driver modules; it only answers HID reports the way the
device spec in the test plan describes, and logs every open / write / read / close as an event.

The cabled K100 RGB AIR also has its firmware version (property 13) and two stored files, `6D61`
and `6D62`, that handle 1 can open, measure, read and (for `6D62`) write, as in
docs/PROTOCOLS.md 2.12 and 2.13. That write is as strict as `tests/k100_fake.py`: it is
accepted only as one packet `08 06 01 88 00 00 00` + 136 bytes that are one of the two proven
images, on handle 1 opened on `6D62`, right after that open and its length request. Anything
else that could write a stored file (command 06
or 07 to a handle other than 0, on any device), and any read with a time-out below 1 ms, raises
SimViolation and is kept in `UsbSim.violations`: a store session would turn an error into a
result, so a golden step checks that list afterwards (see adapter_new.store_effect).
"""
import hashlib

from leanrgbcontrol import hidutil
from leanrgbcontrol.storetrial import images as trial

VID = hidutil.CORSAIR_VID

# kind -> (pid, interface, usage page, usage, (input len, output len), second-interface usage page, usage)
KINDS = {
    "k100air": (0x1BAB, 1, 0xFF42, 0x0001, (1025, 1025), 0xFF42, 0x0002),
    "ironclaw": (0x1B4C, 1, 0xFF42, 0x0001, (65, 65), 0xFF42, 0x0002),
    "receiver": (0x1BA6, 1, 0xFF42, 0x0001, (65, 65), 0xFF42, 0x0002),
    "mm800": (0x1B3B, 0, 0xFFC2, 0x0001, (0, 65), 0x0001, 0x0006),
    "lnp": (0x0C0B, 0, 0xFFC0, 0x0001, (17, 65), 0x0001, 0x0006),
    "lt100": (0x0C23, 0, 0xFFC0, 0x0001, (17, 65), 0x0001, 0x0006),
}
BRAGI_KINDS = ("k100air", "ironclaw", "receiver")
HUB_KINDS = ("lnp", "lt100")

# Bragi commands and properties
SET_PROP, GET_PROP, CLOSE, WRITE, CONTINUE, OPEN, PING = 0x01, 0x02, 0x05, 0x06, 0x07, 0x0D, 0x12
PROP_BRIGHTNESS, PROP_MODE, PROP_PID, PROP_CHILDREN = 0x02, 0x03, 0x12, 0x36
OK, NOT_OPEN_OR_UNSUPPORTED, UNKNOWN, REJECTED = 0, 3, 5, 9
WANT_REPLY = 0x08

DEFAULT_ENDPOINTS = {"k100air": [0x22, 0x01], "ironclaw": [0x01], "receiver": []}
HUB_REPLY = [0] * 16

# The cabled K100 RGB AIR's stored files (docs/PROTOCOLS.md 2.12, 2.13).
PROP_FIRMWARE = 0x13
READ_FILE, FILE_LENGTH = 0x08, 0x09
FILE_HANDLE = 1
FILE_LAYERS, FILE_EFFECT = 0x6D61, 0x6D62
MISSING = 1
MODE_SOFTWARE = 2
K100AIR_FIRMWARE = "050D5100"                  # 5.13.81
# The two proven images, independent of the app's constants: factory header, or static prefix and
# B G R, then the known LED list (bytes 11 to 135).
PROVEN_FACTORY_HEADER = bytes.fromhex("22000304000001FFFFFFFF")
PROVEN_STATIC_PREFIX = bytes.fromhex("7E200100000001FF")
PROVEN_LIST_SHA256 = "5f110e210d64fab5e91bcbc4e53dc495e1c24d2103df329a091c36d153e11550"
WRITE_LENGTH = 136


class SimViolation(BaseException):
    """Something reached the simulated bus that must never be sent. A BaseException, so that no
    `except Exception` in the code under test can turn it into a result."""


def _proven_image(image: bytes) -> bool:
    return (len(image) == WRITE_LENGTH and hashlib.sha256(image[11:]).hexdigest() == PROVEN_LIST_SHA256
            and (image[0:11] == PROVEN_FACTORY_HEADER or image[0:8] == PROVEN_STATIC_PREFIX))


class _BragiNode:
    """State of one Bragi device id: properties, open handles, write-packet counter.

    `files` (resource number -> bytes) is given only to the cabled K100 RGB AIR; `firmware`
    (the 4 bytes of property 13) likewise. Without them the node answers as it always did.
    """

    def __init__(self, pid, endpoints, opts, extra_props=None, *, files=None, firmware=None, chunk=0):
        self.props = {PROP_MODE: 1, PROP_BRIGHTNESS: 1000}
        if pid is not None:
            self.props[PROP_PID] = pid
        self.props.update(extra_props or {})
        self.endpoints = list(endpoints)
        self.stuck_hardware = opts.get("stuck_hardware", False)
        self.reject_write_at = opts.get("reject_write_at")
        self.reject_set_prop = list(opts.get("reject_set_prop", []))
        self.reject_ping = opts.get("reject_ping", False)
        self.handles = set()
        self.packet = 0
        self.files = None if files is None else {number: bytes(data) for number, data in files.items()}
        self.firmware = None if firmware is None else bytes(firmware)
        self.file_handles = {}             # handle -> [resource, read position]
        self.file_writes = 0               # write packets to a stored file that were taken
        self.chunk = chunk                 # data bytes per file read reply
        self.recent = []                   # (command, first 3 argument bytes) of the last two requests
        self.before = []                   # the same, as it was before the request being handled

    def _file_request(self, cmd, args):
        """(status, data) for a request on a stored file; None when it is not one (answered as before)."""
        arg = lambda i: args[i] if i < len(args) else 0  # noqa: E731
        if self.files is None:
            return None
        if cmd == OPEN:
            resource = arg(1) | (arg(2) << 8)
            if arg(0) != FILE_HANDLE or resource <= 0xFF:
                return None
            if self.props[PROP_MODE] != MODE_SOFTWARE:
                return NOT_OPEN_OR_UNSUPPORTED, []
            if FILE_HANDLE in self.file_handles or FILE_HANDLE in self.handles:
                return NOT_OPEN_OR_UNSUPPORTED, []
            if resource not in self.files:
                return MISSING, []
            self.file_handles[FILE_HANDLE] = [resource, 0]
            return OK, []
        if cmd == CLOSE:
            if arg(1) not in self.file_handles:
                return None
            del self.file_handles[arg(1)]
            return OK, []
        if cmd not in (FILE_LENGTH, READ_FILE):
            return None
        if self.props[PROP_MODE] != MODE_SOFTWARE:
            return NOT_OPEN_OR_UNSUPPORTED, []
        if arg(0) not in self.file_handles:
            return MISSING, []
        resource, position = self.file_handles[arg(0)]
        contents = self.files[resource]
        if cmd == FILE_LENGTH:
            length = len(contents)
            return OK, [length & 0x0F, 0x0D] + list(length.to_bytes(4, "little"))
        self.file_handles[arg(0)][1] = position + self.chunk
        return OK, list(contents[position:position + self.chunk])

    def write_file(self, args):
        """Command 06 to handle 1: the one write the simulator takes. Anything else is a SimViolation."""
        handle = args[0] if args else None
        if self.files is None:
            raise SimViolation(f"write to handle {handle} of a device that has no stored files")
        bound = self.file_handles.get(handle)
        if handle != FILE_HANDLE or bound is None or bound[0] != FILE_EFFECT:
            raise SimViolation(f"write to handle {handle}, which is not open on 6D62")
        length = int.from_bytes(bytes(args[1:5]), "little")
        if length != WRITE_LENGTH:
            raise SimViolation(f"write with length field {length}, not {WRITE_LENGTH}")
        if any(args[5 + WRITE_LENGTH:]):
            raise SimViolation("write carries bytes after the 136 bytes")
        image = bytes(args[5:5 + WRITE_LENGTH])
        if not _proven_image(image):
            raise SimViolation("write of 136 bytes that are not one of the two proven images")
        if self.before != [(OPEN, (FILE_HANDLE, 0x62, 0x6D)), (FILE_LENGTH, (FILE_HANDLE, 0, 0))]:
            raise SimViolation("write not right after the open of 6D62 on handle 1 and its length request")
        if self.props[PROP_MODE] != MODE_SOFTWARE:
            return NOT_OPEN_OR_UNSUPPORTED, []
        self.file_writes += 1
        self.files[FILE_EFFECT] = image
        return OK, []

    def handle(self, cmd, args):
        """Return (status, data bytes) for one request."""
        arg = lambda i: args[i] if i < len(args) else 0  # noqa: E731
        self.before = self.recent
        self.recent = (self.recent + [(cmd, (arg(0), arg(1), arg(2)))])[-2:]
        answered = self._file_request(cmd, args)
        if answered is not None:
            return answered
        if cmd == GET_PROP:
            if arg(0) == PROP_FIRMWARE and self.firmware is not None:
                return OK, list(self.firmware)
            if arg(0) not in self.props:
                return UNKNOWN, []
            value = self.props[arg(0)]
            return OK, [value & 0xFF, (value >> 8) & 0xFF]
        if cmd == SET_PROP:
            if arg(0) in self.reject_set_prop:
                return REJECTED, []
            if not (arg(0) == PROP_MODE and self.stuck_hardware):
                self.props[arg(0)] = arg(2) | (arg(3) << 8) | (arg(4) << 16)
            return OK, []
        if cmd == OPEN:
            if arg(1) not in self.endpoints:
                return NOT_OPEN_OR_UNSUPPORTED, []
            self.handles.add(arg(0))
            return OK, []
        if cmd == CLOSE:
            if arg(1) not in self.handles:
                return NOT_OPEN_OR_UNSUPPORTED, []
            self.handles.discard(arg(1))
            return OK, []
        if cmd in (WRITE, CONTINUE) and arg(0) != 0:
            if cmd == CONTINUE:
                raise SimViolation(f"command 07 to handle {arg(0)}")
            return self.write_file(args)
        if cmd in (WRITE, CONTINUE):
            self.packet = 1 if cmd == WRITE else self.packet + 1
            return (REJECTED if self.packet == self.reject_write_at else OK), []
        if cmd == PING:
            return (REJECTED if self.reject_ping else OK), []
        return UNKNOWN, []


class _Device:
    """One simulated physical device (with its Bragi nodes, if any)."""

    def __init__(self, spec):
        self.name = spec["name"]
        self.kind = spec["kind"]
        pid, iface, page, usage, lengths, page2, usage2 = KINDS[self.kind]
        pid = spec.get("pid", pid)
        self.pid = pid
        self.lengths = tuple(spec.get("report_lengths", lengths))
        self.silent = spec.get("silent", False)
        self.fail_writes = spec.get("fail_writes", False)
        self.open_fails = spec.get("open_fails", False)
        self.unplugged = False
        self.path = f"sim/{self.name}/if{iface}".encode()
        self.interfaces = [
            self._entry(self.path, iface, page, usage),
            self._entry(f"sim/{self.name}/if2".encode(), 2, page2, usage2),
        ]
        self.nodes = {}
        if self.kind in BRAGI_KINDS:
            children = spec.get("children", {})
            extra = {}
            if self.kind == "receiver":
                extra[PROP_CHILDREN] = sum(1 << n for n in children)
            stored = {}
            if self.kind == "k100air":
                stored = {"files": spec.get("files", {FILE_LAYERS: trial.LAYER_LIST, FILE_EFFECT: trial.FACTORY_IMAGE}),
                          "firmware": bytes.fromhex(spec.get("firmware", K100AIR_FIRMWARE)),
                          "chunk": self.lengths[0] - 4}
            self.nodes[0] = self._node(pid, spec.get("endpoints", DEFAULT_ENDPOINTS[self.kind]), spec, extra,
                                       **stored)
            for n, child in children.items():
                endpoints = [0x22, 0x01] if child.get("per_led_endpoint") else [0x01]
                self.nodes[n] = self._node(child["pid"], child.get("endpoints", endpoints), child)

    @staticmethod
    def _node(pid, endpoints, opts, extra=None, **stored):
        return _BragiNode(pid, endpoints, opts, extra, **stored)

    @property
    def write_fails(self):
        return self.fail_writes or self.unplugged

    @property
    def mute(self):
        return self.silent or self.unplugged

    def _entry(self, path, iface, page, usage):
        return {"path": path, "vendor_id": VID, "product_id": self.pid, "interface_number": iface,
                "usage_page": page, "usage": usage, "serial_number": "", "release_number": 0,
                "manufacturer_string": "Corsair", "product_string": f"sim {self.kind}"}

    def replies_to(self, data):
        """Input reports the device produces for one output report."""
        if self.kind in HUB_KINDS:
            return [list(HUB_REPLY)]
        if self.kind not in BRAGI_KINDS or len(data) < 3:
            return []
        target, cmd, args = data[1], data[2], list(data[3:])
        if cmd in (WRITE, CONTINUE) and args and args[0] != 0:
            if len(data) != self.lengths[1] or data[0] != 0x00 or target != WANT_REPLY:
                raise SimViolation("write to a stored file that is not one 08 packet of one output report")
        device_id = target & 0x07
        node = self.nodes.get(device_id)
        status, payload = node.handle(cmd, args) if node else (UNKNOWN, [])
        if not target & WANT_REPLY:
            return []
        reply = [device_id, cmd, status] + payload
        return [reply + [0] * max(0, self.lengths[0] - 1 - len(reply))]


class _Handle:
    """What `hidutil.open_path` returns: a minimal `hid.device` stand-in."""

    def __init__(self, sim, device):
        self._sim = sim
        self._device = device
        self._queue = []

    def write(self, data):
        data = bytes(data)
        self._sim._log({"op": "write", "dev": self._device.name, "len": len(data), "hex": data.rstrip(b"\0").hex()})
        if self._device.write_fails:
            return -1
        try:
            replies = self._device.replies_to(data)
        except SimViolation as exc:
            self._sim.violations.append(str(exc))
            raise
        if not self._device.mute:
            self._queue.extend(replies)
        return len(data)

    def read(self, size, timeout_ms=0):
        self._sim._log({"op": "read", "dev": self._device.name, "size": size, "timeout": timeout_ms})
        if not isinstance(timeout_ms, int) or timeout_ms < 1:
            self._sim.violations.append(f"read with time-out {timeout_ms!r}")
            raise SimViolation(f"read with time-out {timeout_ms!r}: below 1 ms the HID library waits for ever")
        if self._device.mute or not self._queue:
            return []
        return self._queue.pop(0)[:size]

    def error(self):
        return "sim write error" if self._device.write_fails else ""

    def close(self):
        self._sim._log({"op": "close", "dev": self._device.name})


class UsbSim:
    active = None                          # the installed simulator, while a test has one installed

    def __init__(self, world):
        self._devices = [_Device(spec) for spec in world]
        self._events = []
        self.violations = []               # every SimViolation, also those the code under test caught

    # -- hidutil replacements ---------------------------------------------------------------------
    def _enumerate(self, vid=0, pid=0):
        return [dict(entry) for d in self._devices if not d.unplugged for entry in d.interfaces
                if vid in (0, entry["vendor_id"]) and pid in (0, entry["product_id"])]

    def _by_path(self, path):
        path = path if isinstance(path, bytes) else str(path).encode()
        for d in self._devices:
            if d.path == path:
                return d
        return None

    def _open_path(self, path):
        device = self._by_path(path)
        if device is None:
            raise OSError("open failed")
        if device.unplugged:
            raise OSError("sim: device unplugged")
        if device.open_fails:
            raise OSError("sim: open failed")
        self._log({"op": "open", "dev": device.name})
        return _Handle(self, device)

    def _report_lengths(self, path):
        device = self._by_path(path)
        return device.lengths if device and not device.unplugged else (0, 0)

    def install(self, monkeypatch):
        monkeypatch.setattr(hidutil.hid, "enumerate", self._enumerate)
        monkeypatch.setattr(hidutil, "open_path", self._open_path)
        monkeypatch.setattr(hidutil, "report_lengths", self._report_lengths)
        monkeypatch.setattr(UsbSim, "active", self)

    def node(self, device, device_id=0):
        """The Bragi node `device_id` of the simulated device named `device` (for tests)."""
        return next(d for d in self._devices if d.name == device).nodes[device_id]

    # -- test control -----------------------------------------------------------------------------
    def _log(self, event):
        self._events.append(event)

    def take_events(self):
        events, self._events = self._events, []
        return events

    def poke(self, device, action):
        matches = [x for x in self._devices if x.name == device]
        if not matches:
            raise ValueError(f"unknown device {device!r}")
        d = matches[0]
        if action == "revert" or action.startswith("revert:"):
            device_id = int(action.split(":")[1]) if ":" in action else 0
            d.nodes[device_id].props[PROP_MODE] = 1
        elif action == "silence":
            d.silent = True
        elif action == "unsilence":
            d.silent = False
        elif action == "fail_writes":
            d.fail_writes = True
        elif action == "unplug":
            d.unplugged = True
        else:
            raise ValueError(f"unknown poke action {action!r}")
