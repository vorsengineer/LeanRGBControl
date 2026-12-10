"""Find the connected lights, in window-row order.

Cable, pad and hub detection only enumerates; the receiver is the one device opened, to ask for
its children. A failure on one product or one receiver is logged and the rest are still found.
"""
import logging
import math
from dataclasses import dataclass

from leanrgbcontrol import wire_bragi as bragi
from leanrgbcontrol.catalog import PRODUCTS, RECEIVER_IDS, RECEIVER_MATCH, VENDOR_ID, product_for_child
from leanrgbcontrol.lights import BRAGI_TIMEOUT_MS, BragiLight, HubLight, PadLight

log = logging.getLogger(__name__)

MAX_HUB_LEDS = 204


@dataclass(frozen=True)
class ReceiverChildren:
    """What detection did with the children one receiver listed."""
    listed: frozenset | None    # child numbers the receiver listed; None when the list was unreadable
    accounted: frozenset        # children turned into lights, skipped as cabled, or with a readable unsupported product id
    pending: frozenset          # children listed whose product id could not be read


@dataclass(frozen=True)
class Scan:
    lights: list
    receivers: dict             # HID path (as enumerate gives it) -> ReceiverChildren


_UNREADABLE = ReceiverChildren(None, frozenset(), frozenset())


def _defaults(enumerate_hid, open_link):
    if enumerate_hid is None:
        from leanrgbcontrol import hidutil
        enumerate_hid = hidutil.hid.enumerate
    if open_link is None:
        from leanrgbcontrol import link
        open_link = link.open_link
    return enumerate_hid, open_link


def find_lights(settings, *, enumerate_hid=None, open_link=None) -> list:
    """Every light found: cabled modern peripherals, receiver children, pad, then hubs."""
    return scan(settings, enumerate_hid=enumerate_hid, open_link=open_link).lights


def scan(settings, *, enumerate_hid=None, open_link=None) -> Scan:
    """The lights `find_lights` returns, and what was done with each receiver's children."""
    enumerate_hid, open_link = _defaults(enumerate_hid, open_link)

    def by_family(family):
        return [product for product in PRODUCTS if product.family == family]

    def detect(product):
        return _detect(product, settings, enumerate_hid, open_link)

    lights = []
    cabled = set()
    for product in by_family("bragi"):
        found = detect(product)
        if found:
            cabled.add(product)
        lights += found
    through_receivers, receivers = _receiver_lights(enumerate_hid, open_link, cabled)
    lights += through_receivers
    for product in by_family("pad") + by_family("hub"):
        lights += detect(product)
    return Scan(lights, receivers)


def _detect(product, settings, enumerate_hid, open_link) -> list:
    """One light per matching interface of the product's cable ids; [] (with a warning) on failure."""
    match = {"interface": product.interface, "usage_page": product.usage_page, "usage": product.usage}
    try:
        return [_light(product, entry["path"], settings, open_link)
                for entry in _matching(enumerate_hid, product.cable_ids, match)]
    except Exception as exc:
        log.warning("Detecting %s (%s) failed: %s", product.label,
                    ", ".join(f"{pid:04X}" for pid in product.cable_ids), exc, exc_info=True)
        return []


def _light(product, path, settings, open_link):
    if product.family == "bragi":
        return BragiLight(product, path, open_link)
    if product.family == "pad":
        return PadLight(product, path, open_link)
    leds, scale = hub_setup(product, settings)
    return HubLight(product, path, open_link, leds=leds, scale=scale)


def _matching(enumerate_hid, product_ids, match) -> list[dict]:
    entries = []
    for product_id in product_ids:
        for entry in enumerate_hid(VENDOR_ID, product_id):
            if _matches(entry, match):
                entries.append(entry)
    return entries


def _matches(entry, match) -> bool:
    return all(want is None or entry[field] == want for field, want in (
        ("interface_number", match["interface"]),
        ("usage_page", match["usage_page"]),
        ("usage", match["usage"]),
    ))


def _receiver_lights(enumerate_hid, open_link, cabled) -> tuple[list, dict]:
    """Lights reached through each receiver, skipping products already found by cable, and a
    ReceiverChildren per receiver path."""
    lights = []
    receivers = {}
    for receiver_id in RECEIVER_IDS:
        try:
            entries = _matching(enumerate_hid, (receiver_id,), RECEIVER_MATCH)
        except Exception as exc:
            log.warning("Detecting receiver %04X failed: %s", receiver_id, exc, exc_info=True)
            continue
        for entry in entries:
            try:
                lights += _children_of(entry["path"], open_link, cabled, receivers)
            except Exception as exc:
                log.warning("Reading receiver %04X children failed: %s", receiver_id, exc, exc_info=True)
                if "path" in entry:
                    receivers.setdefault(entry["path"], _UNREADABLE)   # the list itself was not read
    return lights, receivers


def _children_of(path, open_link, cabled, receivers) -> list:
    """The receiver's lights; records its ReceiverChildren in `receivers`.

    Once the list is read, every listed child counts as pending until all of them were worked
    through and the link closed, so a failure part way still reports the list.
    """
    link = open_link(path, strict_writes=False)
    try:
        found = []
        accounted, pending = set(), set()
        mask = _read_property(link, 0, bragi.PROP_CHILDREN)
        if mask is None:
            receivers[path] = _UNREADABLE
            return found
        listed = frozenset(bragi.children_from_mask(mask))
        receivers[path] = ReceiverChildren(listed, frozenset(), listed)
        for child in bragi.children_from_mask(mask):
            product_id = _read_property(link, child, bragi.PROP_PRODUCT_ID)
            (pending if product_id is None else accounted).add(child)
            product = None if product_id is None else product_for_child(product_id)
            if product is None:
                shown = "unreadable" if product_id is None else f"{product_id:04X}"
                log.warning("Receiver child %d has an unknown product id (%s); skipped", child, shown)
                continue
            if product in cabled:
                continue                  # driven by cable instead
            found.append(BragiLight(product, path, open_link, child=child))
    finally:
        link.close()
    receivers[path] = ReceiverChildren(listed, frozenset(accounted), frozenset(pending))
    return found


def receiver_children(*, enumerate_hid=None, open_link=None) -> dict:
    """HID path -> the child numbers each receiver lists now, or None when its list could not be read.

    Sends one request per receiver, to the receiver itself. Never raises; failures are logged at
    DEBUG only, as this runs on every pass.
    """
    enumerate_hid, open_link = _defaults(enumerate_hid, open_link)
    children = {}
    for receiver_id in RECEIVER_IDS:
        try:
            for entry in _matching(enumerate_hid, (receiver_id,), RECEIVER_MATCH):
                children[entry["path"]] = _listed(entry["path"], open_link)
        except Exception:
            log.debug("Listing receiver %04X failed", receiver_id, exc_info=True)
    return children


def _listed(path, open_link) -> frozenset | None:
    try:
        link = open_link(path, strict_writes=False)
        try:
            mask = _read_property(link, 0, bragi.PROP_CHILDREN)
        finally:
            link.close()
    except Exception:
        log.debug("Reading the children of receiver %r failed", path, exc_info=True)
        return None
    if mask is None:
        log.debug("Receiver %r gave no usable children list", path)
        return None
    return frozenset(bragi.children_from_mask(mask))


def _read_property(link, target, prop):
    link.send(bragi.read_property(target, prop))
    return bragi.reply_value(link.read(link.out_len - 1, BRAGI_TIMEOUT_MS))


def hub_setup(product, settings) -> tuple[list[int], float]:
    """LED count per channel and output scale for a hub, from the settings."""
    return _hub_leds(product, settings), _hub_scale(product, settings)


def _hub_leds(product, settings) -> list[int]:
    default = list(product.default_leds)
    if product.leds_setting not in settings:
        return default
    value = settings[product.leds_setting]
    try:
        if not isinstance(value, list):
            counts = [_count(value)] * len(default)
        elif len(default) > 1:            # only a multi-channel hub takes one count per channel
            counts = [_count(n) for n in value]
        else:
            counts = []
    except (TypeError, ValueError, OverflowError):
        counts = []
    if not counts:
        log.warning("Setting %s=%r is not usable; using %s", product.leds_setting, value, default)
        return default
    return [min(max(n, 0), MAX_HUB_LEDS) for n in counts]


def _hub_scale(product, settings) -> float:
    default = product.default_scale
    if product.scale_setting is None or product.scale_setting not in settings:
        return default
    value = settings[product.scale_setting]
    try:
        if isinstance(value, bool):
            raise TypeError("a boolean is not a scale")
        scale = float(value)
        if math.isnan(scale):
            raise ValueError("NaN is not a scale")
    except (TypeError, ValueError):
        log.warning("Setting %s=%r is not usable; using %s", product.scale_setting, value, default)
        return default
    return min(max(scale, 0.0), 1.0)


def _count(value) -> int:
    """One LED count as an int; a boolean is not a count."""
    if isinstance(value, bool):
        raise TypeError("a boolean is not an LED count")
    return int(value)
