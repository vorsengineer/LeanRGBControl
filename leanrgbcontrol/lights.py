"""One light per controllable device: set a static colour, keep it alive, hand it back.

Each light builds its packets with the wire module of its protocol family and sends them over a
link from `open_link(path, *, strict_writes)`.
"""
import logging
from contextlib import contextmanager
from pathlib import Path

from leanrgbcontrol import k100_store
from leanrgbcontrol import wire_bragi as bragi
from leanrgbcontrol import wire_hub as hub
from leanrgbcontrol import wire_pad as pad
from leanrgbcontrol.k100_store import run_effect

log = logging.getLogger(__name__)

BRAGI_TIMEOUT_MS = 500
HUB_TIMEOUT_MS = 100
PAD_TIMEOUT_MS = 50
STORE_TIMEOUT_MS = 200        # reads after the packets that store an effect in a hub's memory

RECEIVER = 0                  # device ID of the receiver itself
ALL_HANDLES = (0, 1, 2)
HANDLE = 0                    # the handle this tool opens its lighting endpoint on

CHILD_HINT = " (dongle link may be stuck; re-plug the receiver or wake the device)"


class LightError(RuntimeError):
    """A lighting operation failed; the message names the device."""


def _describe(light, product, wireless: bool) -> None:
    light.key = product.config_key(wireless)
    light.label = product.label
    light.subtitle = product.subtitle(wireless)
    light.name = product.name(wireless)


@contextmanager
def _opened(open_link, path: bytes, *, strict_writes: bool):
    """A link for one operation, closed at its end whatever happens."""
    link = open_link(path, strict_writes=strict_writes)
    try:
        yield link
    finally:
        link.close()


class BragiLight:
    """A modern peripheral, by cable (`child` 0) or as receiver child `child` (1 to 7).

    The interface is opened for each operation and closed at its end. A product with a stored
    effect can have it read or written by cable only, through `store_effect`; that runs the
    guarded store sequence of `k100_store`, which opens the interface itself with `store_opener`.
    """

    needs_keepalive = True

    def __init__(self, product, path: bytes, open_link, *, child: int = 0, store_opener=None):
        _describe(self, product, wireless=child > 0)
        self._product = product
        self._path = path
        self._open_link = open_link
        self._target = child
        self._store_opener = store_opener
        self._rgb = None

    @property
    def can_store(self) -> bool:
        return self._product.stored_effect and self._target == 0

    @property
    def store_needs_cable(self) -> bool:
        """A product with a stored effect, reached through the receiver: its row asks for the cable."""
        return self._product.stored_effect and self._target > 0

    def store_effect(self, intent: str, *, rgb=None, replace_sha256: str | None = None, copy_folder: Path,
                     should_stop=lambda: False, note=lambda: None) -> k100_store.StoreResult:
        """Read or write the stored effect (one click); see `k100_store.run_effect`.

        Raises ValueError, sending nothing, unless `can_store`. Never raises otherwise: should the
        sequence raise all the same, the result counts the store as written and unverified.
        """
        if not self.can_store:
            raise ValueError(f"{self.name}: cannot store its effect")
        opener = self._store_opener or k100_store.open_effect_device
        try:
            return run_effect(self._path, intent=intent, rgb=rgb, replace_sha256=replace_sha256,
                              copy_folder=copy_folder, should_stop=should_stop, note=note, opener=opener)
        except Exception as exc:
            log.error("%s: store sequence raised %s", self.name, type(exc).__name__)
            return k100_store.StoreResult(intent, k100_store.NOT_VERIFIED, written=True, found="unknown",
                                          reason="internal error", first_sent=True)

    def set_color(self, rgb) -> None:
        # remembered first, so a later keep-alive can re-apply it if it finds the device out of software mode
        self._rgb = tuple(rgb)
        self._apply(self._rgb)

    def keepalive(self) -> None:
        """Ping and read the mode; re-apply the colour unless the device is in software mode."""
        if self._rgb is None:
            return
        with self._link() as link:
            _request(link, bragi.ping(self._target))
            mode = _read_mode(link, self._target)
        if mode != bragi.MODE_SOFTWARE:
            log.info("%s: mode %s, re-applying colour", self.name, mode)
            self._apply(self._rgb)

    def release(self) -> None:
        """Back to the onboard effect. Every status is ignored."""
        with self._link() as link:
            _close_handles(link, self._target)
            _request(link, bragi.write_property(self._target, bragi.PROP_MODE, bragi.MODE_HARDWARE))

    def close(self) -> None:
        """Nothing is held between operations."""

    def _link(self):
        return _opened(self._open_link, self._path, strict_writes=False)

    def _apply(self, rgb) -> None:
        if self._target != RECEIVER:
            with self._link() as link:
                if _read_mode(link, RECEIVER) != bragi.MODE_SOFTWARE:
                    _switch_to_software(link, RECEIVER)
                    _read_mode(link, RECEIVER)            # read back, but the value is not checked
        with self._link() as link:
            if _read_mode(link, self._target) != bragi.MODE_SOFTWARE:
                _switch_to_software(link, self._target)
                if _read_mode(link, self._target) != bragi.MODE_SOFTWARE:
                    hint = CHILD_HINT if self._target != RECEIVER else ""
                    raise LightError(f"{self.name}: could not enter software mode{hint}")
            brightness = self._product.device_brightness
            _request(link, bragi.write_property(self._target, bragi.PROP_BRIGHTNESS, brightness))
            _request(link, bragi.close_handle(self._target, HANDLE))
            frame = self._open_lighting_endpoint(link, rgb)
            for packet in bragi.lighting_packets(self._target, HANDLE, frame, link.out_len):
                status = bragi.reply_status(_request(link, packet))
                if status != 0:
                    raise LightError(f"{self.name}: lighting write failed (status {status})")

    def _open_lighting_endpoint(self, link, rgb) -> list[int]:
        """Open the per-LED endpoint, else the planar one; return the colour buffer it takes."""
        leds = self._product.leds
        if self._endpoint_opens(link, bragi.ENDPOINT_PER_LED):
            return bragi.per_led_frame(rgb, leds)
        if self._endpoint_opens(link, bragi.ENDPOINT_PLANAR):
            return bragi.planar_frame(rgb, leds)
        raise LightError(f"{self.name}: no lighting endpoint")

    def _endpoint_opens(self, link, endpoint: int) -> bool:
        reply = _request(link, bragi.open_endpoint(self._target, HANDLE, endpoint))
        return bragi.reply_status(reply) == 0


def _request(link, payload) -> bytes:
    """Send one modern-peripheral request and read its reply."""
    link.send(payload)
    return link.read(link.out_len - 1, BRAGI_TIMEOUT_MS)


def _close_handles(link, target: int) -> None:
    for handle in ALL_HANDLES:
        _request(link, bragi.close_handle(target, handle))


def _read_mode(link, target: int) -> int | None:
    """The lighting mode of `target`, or None when it cannot be read."""
    return bragi.reply_value(_request(link, bragi.read_property(target, bragi.PROP_MODE)))


def _switch_to_software(link, target: int) -> None:
    """Close every handle of `target`, then set its mode to software. Statuses are ignored."""
    _close_handles(link, target)
    _request(link, bragi.write_property(target, bragi.PROP_MODE, bragi.MODE_SOFTWARE))


class HubLight:
    """A lighting hub with one LED count per channel.

    The link is opened on first use and kept; `close()` drops it and any later call reopens it.
    """

    needs_keepalive = True
    can_store = True
    store_needs_cable = False

    def __init__(self, product, path: bytes, open_link, *, leds: list[int], scale: float):
        _describe(self, product, wireless=False)
        self._path = path
        self._open_link = open_link
        self._leds = list(leds)
        self._channels = len(product.default_leds)     # channels the hub really has
        self._scale = scale
        self._held = None

    def set_color(self, rgb) -> None:
        scaled = self._scaled(rgb)
        link = self._link()
        for channel, leds in enumerate(self._leds):
            for packet in hub.channel_packets(channel, leds, scaled):
                self._request(link, packet)
        self._commit(link)

    def store(self, rgb) -> None:
        """Store a static colour in the hub's memory; the hub shows it when the host stops driving it."""
        self._store(hub.EFFECT_STATIC, self._scaled(rgb))

    def store_rainbow(self) -> None:
        """Store the rainbow effect in the hub's memory."""
        self._store(hub.EFFECT_RAINBOW, (0, 0, 0))

    def keepalive(self) -> None:
        """Re-send the commit so the hub stays on the host's colour."""
        self._commit(self._link())

    def release(self) -> None:
        """Every channel back to hardware mode, then the link is closed."""
        try:
            link = self._link()
            for channel in range(len(self._leds)):
                self._request(link, hub.channel_mode(channel, software=False))
        finally:
            self.close()

    def close(self) -> None:
        link, self._held = self._held, None
        if link is not None:
            link.close()

    def _link(self):
        if self._held is None:
            self._held = self._open_link(self._path, strict_writes=True)
        return self._held

    @staticmethod
    def _request(link, payload) -> bytes:
        link.send(payload)
        return link.read(link.in_len, HUB_TIMEOUT_MS)

    def _commit(self, link) -> None:
        if not self._request(link, hub.commit()):
            raise LightError(f"{self.name}: no reply to commit")

    def _scaled(self, rgb) -> tuple[int, ...]:
        return tuple(int(value * self._scale) for value in rgb)

    def _store(self, effect: int, rgb) -> None:
        """Store `effect` on every real channel with LEDs, then commit. Replies are read and discarded."""
        link = self._link()
        packets = [packet
                   for channel, leds in enumerate(self._leds[:self._channels])
                   for packet in hub.store_packets(channel, leds, effect, rgb)]
        for packet in [*packets, hub.commit()]:
            link.send(packet)
            link.read(link.in_len, STORE_TIMEOUT_MS)


class PadLight:
    """The MM800 mousepad. It holds its colour without a keep-alive."""

    needs_keepalive = False
    can_store = False
    store_needs_cable = False

    def __init__(self, product, path: bytes, open_link):
        _describe(self, product, wireless=False)
        self._path = path
        self._open_link = open_link

    def set_color(self, rgb) -> None:
        self._send(pad.takeover() + [pad.zone_colours(tuple(rgb))])

    def keepalive(self) -> None:
        """The pad keeps software mode on its own."""

    def release(self) -> None:
        self._send(pad.hand_back())

    def close(self) -> None:
        """Nothing is held between operations."""

    def _send(self, packets) -> None:
        """Send each packet, then wait for a reply that is never examined (it also spaces the packets)."""
        with _opened(self._open_link, self._path, strict_writes=True) as link:
            for packet in packets:
                link.send(packet)
                link.read(link.in_len, PAD_TIMEOUT_MS)
