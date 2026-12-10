"""The K100 RGB AIR as the store trial tests see it: the survey's device model, extended.

On top of `FakeDevice` it answers get property 13 with a firmware version, puts the low four
bits of the length and `0D` in bytes 3 and 4 of every length reply (as the keyboard does:
`6D62` answers `08 0D 88 00 00 00`), and takes command 06 (write): status 3 in hardware mode,
status 1 on a handle that holds nothing, otherwise status 0 and the first 136 data bytes act
on the open file as `write_effect` says. A write whose length field is not 136, or on a handle bound to another
file than `6D62`, fails the test (AssertionError). The misbehaviours of `FakeDevice` work for these
commands as for every other. Added for the write: a packet the HID layer fails (`fail_write`),
input that arrives after a reply (`input_after`) and other leading bytes in the length reply
(`length_lead`).
"""
from leanrgbcontrol import wire_bragi as wb
from leanrgbcontrol.storetrial import images
from leanrgbcontrol.storetrial.guard import TrialLink
from tests.onboard_fake import GET, LENGTH, OPEN, STATUS_BUSY, STATUS_MISSING, STATUS_OK, FakeDevice

WRITE = 0x06
PROP_FIRMWARE = 0x13
WRITE_DATA_START = 7               # payload bytes 0 to 6: 08 06 handle and the 32-bit length


class TrialDevice(FakeDevice):
    """A cabled K100 RGB AIR holding the factory profile: `6D61` the layer list, `6D62` the factory image.

    `firmware` and `firmware_status` answer get property 13. `write_effect` decides what an
    accepted write does: "store" replaces the file's contents with the 136 bytes sent,
    "ignore" leaves them as they were, "garble" replaces them with other bytes of the same
    length. `writes_taken` counts the write packets that reached the device.
    """

    def __init__(self, *, report_len: int = 1024, resources: dict | None = None, **kwargs):
        if resources is None:
            resources = {images.FILE_LAYERS: images.LAYER_LIST, images.FILE_EFFECT: images.FACTORY_IMAGE}
        super().__init__(report_len=report_len, resources=resources, **kwargs)
        self.firmware = bytes.fromhex("050D5100")
        self.firmware_status = STATUS_OK
        self.write_effect = "store"
        self.writes_taken = 0
        self.length_lead = None            # when set: bytes 3 and 4 of every length reply
        self._changes = []                 # [resource, contents, opens still to pass]
        self._failing = None               # the command whose next packet the HID layer fails
        self._input_after = None           # [command, input reports] to wait after that reply

    def make_link(self, image) -> TrialLink:
        return TrialLink(self, in_len=self.report_len + 1, out_len=self.out_len, image=image)

    def change_at_open(self, resource: int, contents: bytes, nth: int) -> None:
        """Hold `contents` in `resource` from its `nth` open on (counted from 1, from now)."""
        self._changes.append([resource, bytes(contents), nth])

    def fail_write(self, command: int) -> None:
        """The next packet with `command` is recorded in `writes` but not taken: write returns -1."""
        self._failing = command

    def input_after(self, command: int, *reports) -> None:
        """After the reply to the next packet with `command`, `reports` wait to be read."""
        self._input_after = [command, [bytes(report) for report in reports]]

    # The HID interface.

    def write(self, packet) -> int:
        packet = bytes(packet)
        command = packet[2] if len(packet) > 2 else None
        if self._failing is not None and command == self._failing:
            self._failing = None
            self.writes.append(packet)
            return -1
        written = super().write(packet)
        if self._input_after is not None and command == self._input_after[0]:
            self._waiting.extend(self._padded(report) for report in self._input_after[1])
            self._input_after = None
        return written

    # The device's rules.

    def _answer(self, payload: bytes, command: int) -> bytes:
        if command == OPEN:
            self._count_open(payload[3] | (payload[4] << 8))
            return super()._answer(payload, command)
        if command == GET and payload[2] == PROP_FIRMWARE:
            return self._answer_firmware(command)
        if command == LENGTH:
            return self._answer_length(payload, command)
        if command == WRITE:
            return self._answer_write(payload, command)
        return super()._answer(payload, command)

    def _count_open(self, resource: int) -> None:
        for change in list(self._changes):
            if change[0] == resource:
                change[2] -= 1
                if change[2] <= 0:
                    self.resources[resource] = change[1]
                    self._changes.remove(change)

    def _answer_firmware(self, command: int) -> bytes:
        status = self._take("status", command)
        if status is not None:
            return self._reply(command, status)
        if self.firmware_status != STATUS_OK:
            return self._reply(command, self.firmware_status)
        return self._reply(command, STATUS_OK, self.firmware)

    def _bound_file(self, payload: bytes, command: int):
        """(None, the file open on the packet's handle), or (a refusing reply, None)."""
        status = self._take("status", command)
        if status is not None:
            return self._reply(command, status), None
        if self.mode != wb.MODE_SOFTWARE:
            return self._reply(command, STATUS_BUSY), None
        handle = payload[2]
        if handle not in self.handles:
            return self._reply(command, STATUS_MISSING), None
        return None, self.handles[handle][0]

    def _answer_length(self, payload: bytes, command: int) -> bytes:
        refusal, resource = self._bound_file(payload, command)
        if refusal is not None:
            return refusal
        length = len(self.resources[resource])
        lead = bytes([length & 0x0F, 0x0D]) if self.length_lead is None else bytes(self.length_lead)
        return self._reply(command, STATUS_OK, lead + length.to_bytes(4, "little"))

    def _answer_write(self, payload: bytes, command: int) -> bytes:
        # The guard lets no other write through; should that ever change, the test fails here.
        length = int.from_bytes(payload[3:WRITE_DATA_START], "little")
        if length != images.IMAGE_LENGTH:
            raise AssertionError(f"write with length field {length}, not {images.IMAGE_LENGTH}")
        self.writes_taken += 1
        refusal, resource = self._bound_file(payload, command)
        if refusal is not None:
            return refusal
        if resource != images.FILE_EFFECT:
            raise AssertionError(f"write to a handle bound to {resource:04X}, not {images.FILE_EFFECT:04X}")
        data = bytes(payload[WRITE_DATA_START:WRITE_DATA_START + images.IMAGE_LENGTH])
        if self.write_effect == "store":
            self.resources[resource] = data
        elif self.write_effect == "garble":
            self.resources[resource] = bytes(byte ^ 0x5A for byte in data)
        elif self.write_effect != "ignore":
            raise AssertionError(f"unknown write_effect {self.write_effect!r}")
        return self._reply(command, STATUS_OK)
