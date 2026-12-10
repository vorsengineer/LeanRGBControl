"""Product catalogue: discovery order, display strings and protocol facts."""
from leanrgbcontrol.catalog import PRODUCTS, product_for_child


def test_products_in_discovery_order():
    assert [p.key for p in PRODUCTS] == ["k100air", "ironclaw", "mm800", "lnp", "lt100"]


def test_strings_match_v022():
    by = {p.key: p for p in PRODUCTS}
    k, i, m, n, t = by["k100air"], by["ironclaw"], by["mm800"], by["lnp"], by["lt100"]
    assert (k.config_key(), k.label, k.subtitle(), k.name()) == ("k100air", "K100 RGB AIR", "Keyboard · USB", "K100 RGB AIR (wired)")
    assert (k.config_key(True), k.subtitle(True), k.name(True)) == ("k100air-wl", "Keyboard · Wireless", "K100 RGB AIR (Slipstream wireless)")
    assert (i.label, i.subtitle(), i.name()) == ("IRONCLAW RGB WIRELESS", "Mouse · USB", "IRONCLAW RGB WIRELESS (wired)")
    assert (i.config_key(True), i.subtitle(True), i.name(True)) == ("ironclaw-wl", "Mouse · Wireless", "IRONCLAW RGB WIRELESS (Slipstream wireless)")
    assert (m.label, m.subtitle(), m.name()) == ("MM800 RGB POLARIS", "Mousepad · USB", "MM800 RGB POLARIS")
    assert (n.label, n.subtitle(), n.name()) == ("Lighting Node PRO", "Controller · 2 channels", "Lighting Node PRO")
    assert (t.label, t.subtitle(), t.name()) == ("iCUE LT100 Smart Lighting Tower", "Controller · 1 channel", "iCUE LT100 Smart Lighting Tower")


def test_facts():
    by = {p.key: p for p in PRODUCTS}
    assert (by["k100air"].cable_ids, by["k100air"].wireless_ids, by["k100air"].leds, by["k100air"].device_brightness) == ((0x1BAB,), (0x1BAB,), 137, 999)
    assert (by["ironclaw"].cable_ids, by["ironclaw"].wireless_ids, by["ironclaw"].leds, by["ironclaw"].device_brightness) == ((0x1B4C,), (0x1B4C, 0x1B66, 0x2B32), 6, 1000)
    assert (by["k100air"].interface, by["k100air"].usage_page, by["k100air"].usage) == (1, 0xFF42, 1)
    assert (by["mm800"].cable_ids, by["mm800"].interface, by["mm800"].usage_page) == ((0x1B3B,), 0, 0xFFC2)
    assert (by["lnp"].cable_ids, by["lnp"].usage_page, by["lnp"].leds_setting, by["lnp"].default_leds, by["lnp"].default_scale) == ((0x0C0B,), 0xFFC0, "lighting_node_pro_leds", (120, 120), 1.0)
    assert (by["lt100"].cable_ids, by["lt100"].leds_setting, by["lt100"].default_leds, by["lt100"].scale_setting, by["lt100"].default_scale) == ((0x0C23,), "lt100_leds", (108,), "lt100_brightness", 0.5)


def test_only_the_k100_has_a_stored_effect():
    assert {p.key: p.stored_effect for p in PRODUCTS} == {
        "k100air": True, "ironclaw": False, "mm800": False, "lnp": False, "lt100": False}


def test_product_for_child():
    assert product_for_child(0x1B66).key == "ironclaw" and product_for_child(0x1BAB).key == "k100air"
    assert product_for_child(0x9999) is None
