"""The supported products, described as data."""
from dataclasses import dataclass

VENDOR_ID = 0x1B1C
RECEIVER_IDS = (0x1BA6,)
RECEIVER_MATCH = {"interface": 1, "usage_page": 0xFF42, "usage": 1}


@dataclass(frozen=True)
class Product:
    key: str
    label: str
    kind: str
    family: str                          # "bragi" | "hub" | "pad"
    cable_ids: tuple[int, ...]
    wireless_ids: tuple[int, ...] = ()   # product ids accepted as a receiver child
    interface: int | None = None         # None matches any
    usage_page: int | None = None
    usage: int | None = None
    leds: int = 0                        # bragi: LED slots
    device_brightness: int | None = None
    leds_setting: str | None = None      # hub: config name of the per-channel LED count
    default_leds: tuple[int, ...] = ()   # hub: one entry per channel
    scale_setting: str | None = None     # hub: config name of the output scale
    default_scale: float = 1.0           # hub: factor each colour value is multiplied by
    stored_effect: bool = False          # bragi: its stored effect can be written, by cable only

    def _check(self, wireless: bool) -> None:
        if wireless and not self.wireless_ids:
            raise ValueError(f"{self.label} has no wireless connection")

    def name(self, wireless: bool = False) -> str:
        """Display name. Products that can also be reached wirelessly name their connection."""
        self._check(wireless)
        if wireless:
            return f"{self.label} (Slipstream wireless)"
        if self.wireless_ids:
            return f"{self.label} (wired)"
        return self.label

    def config_key(self, wireless: bool = False) -> str:
        self._check(wireless)
        return f"{self.key}-wl" if wireless else self.key

    def subtitle(self, wireless: bool = False) -> str:
        self._check(wireless)
        if self.family == "hub":
            channels = len(self.default_leds)
            return f"{self.kind} · {channels} channel{'' if channels == 1 else 's'}"
        return f"{self.kind} · {'Wireless' if wireless else 'USB'}"


PRODUCTS: tuple[Product, ...] = (
    Product(
        key="k100air", label="K100 RGB AIR", kind="Keyboard", family="bragi",
        cable_ids=(0x1BAB,), wireless_ids=(0x1BAB,),
        interface=1, usage_page=0xFF42, usage=1,
        leds=137, device_brightness=999, stored_effect=True,
    ),
    Product(
        key="ironclaw", label="IRONCLAW RGB WIRELESS", kind="Mouse", family="bragi",
        cable_ids=(0x1B4C,), wireless_ids=(0x1B4C, 0x1B66, 0x2B32),
        interface=1, usage_page=0xFF42, usage=1,
        leds=6, device_brightness=1000,
    ),
    Product(
        key="mm800", label="MM800 RGB POLARIS", kind="Mousepad", family="pad",
        cable_ids=(0x1B3B,), interface=0, usage_page=0xFFC2,
    ),
    Product(
        key="lnp", label="Lighting Node PRO", kind="Controller", family="hub",
        cable_ids=(0x0C0B,), usage_page=0xFFC0,
        leds_setting="lighting_node_pro_leds", default_leds=(120, 120),
        default_scale=1.0,
    ),
    Product(
        key="lt100", label="iCUE LT100 Smart Lighting Tower", kind="Controller", family="hub",
        cable_ids=(0x0C23,), usage_page=0xFFC0,
        leds_setting="lt100_leds", default_leds=(108,),
        scale_setting="lt100_brightness", default_scale=0.5,
    ),
)


def product_for_child(product_id: int) -> Product | None:
    """The product a receiver child with this product id belongs to, or None."""
    for product in PRODUCTS:
        if product_id in product.wireless_ids:
            return product
    return None
