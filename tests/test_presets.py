import copy

from leanrgbcontrol import presets

CFG = {"color": "FF2000", "sync": True, "brightness": 80, "mode": "off",
       "devices": {"k100air": {"color": "004DFF", "brightness": 60}, "lt100": {"color": "00FF40", "brightness": 30}},
       "presets": {}, "active_preset": None}
FULL = {"color": "8A2BE2", "sync": False, "brightness": 50,
        "devices": {"k100air": {"color": "111111", "brightness": 10}, "mm800": {"color": "222222", "brightness": 20}}}


def fresh_cfg():
    return copy.deepcopy(CFG)


def test_usable_and_full():
    for value in ("FF2000", "#ff2000", {"color": "ff2000"}, copy.deepcopy(FULL)):
        assert presets.is_usable(value) is True, value
    for value in ("", "FF20", "GGGGGG", 5, None, [], {}, {"color": 5}, {"color": "nope"}, True):
        assert presets.is_usable(value) is False, value
    assert presets.is_full(copy.deepcopy(FULL)) is True
    assert presets.is_full({"color": "ff2000"}) is True
    assert presets.is_full("FF2000") is False
    assert presets.is_full({"color": 5}) is False


def test_snapshot_is_a_deep_copy_of_the_setup():
    cfg = fresh_cfg()
    snap = presets.snapshot(cfg)
    assert snap == {"color": "FF2000", "sync": True, "brightness": 80,
                    "devices": {"k100air": {"color": "004DFF", "brightness": 60},
                                "lt100": {"color": "00FF40", "brightness": 30}}}
    for key in ("mode", "presets", "active_preset"):
        assert key not in snap
    snap["devices"]["k100air"]["color"] = "000000"
    snap["devices"]["new"] = {"color": "000000", "brightness": 1}
    assert cfg == CFG


def test_snapshot_fills_missing_device_fields():
    cfg = fresh_cfg()
    cfg["devices"] = {"x": {}}
    assert presets.snapshot(cfg)["devices"] == {"x": {"color": "FF2000", "brightness": 100}}


def test_apply_old_form():
    cfg = fresh_cfg()
    assert presets.apply(cfg, "#004dff") is True
    assert cfg["color"] == "004DFF"
    assert cfg["sync"] is True
    assert cfg["mode"] == "colour"
    assert cfg["brightness"] == 80
    assert cfg["devices"] == CFG["devices"]
    assert cfg["active_preset"] is None


def test_apply_full_form():
    cfg = fresh_cfg()
    value = copy.deepcopy(FULL)
    assert presets.apply(cfg, value) is True
    assert cfg["color"] == "8A2BE2"
    assert cfg["sync"] is False
    assert cfg["brightness"] == 50
    assert cfg["mode"] == "colour"
    assert cfg["devices"]["k100air"] == {"color": "111111", "brightness": 10}
    assert cfg["devices"]["mm800"] == {"color": "222222", "brightness": 20}
    assert cfg["devices"]["lt100"] == {"color": "00FF40", "brightness": 30}
    assert cfg["active_preset"] is None
    # no shared mutable objects between the config and the preset value
    cfg["devices"]["mm800"]["brightness"] = 99
    assert value == FULL


def test_apply_skips_bad_fields_one_by_one():
    cfg = fresh_cfg()
    value = {"color": "8A2BE2", "sync": "yes", "brightness": "x",
             "devices": {"k100air": {"color": "zz", "brightness": 250}, "lt100": "bad"}}
    assert presets.apply(cfg, value) is True
    assert cfg["color"] == "8A2BE2"
    assert cfg["sync"] is True
    assert cfg["brightness"] == 80
    assert cfg["devices"]["k100air"] == {"color": "004DFF", "brightness": 100}
    assert cfg["devices"]["lt100"] == {"color": "00FF40", "brightness": 30}

    cfg = fresh_cfg()
    assert presets.apply(cfg, {"color": "8A2BE2", "devices": 5}) is True
    assert cfg["devices"] == CFG["devices"]

    cfg = fresh_cfg()
    presets.apply(cfg, {"color": "8A2BE2", "brightness": True})
    assert cfg["brightness"] == 80

    cfg = fresh_cfg()
    presets.apply(cfg, {"color": "8A2BE2", "brightness": 49.6})
    assert cfg["brightness"] == 50
    presets.apply(cfg, {"color": "8A2BE2", "brightness": -5})
    assert cfg["brightness"] == 0


def test_apply_skips_non_finite_brightness():
    cfg = fresh_cfg()
    value = {"color": "8A2BE2", "brightness": float("nan"),
             "devices": {"k100air": {"brightness": float("inf")}}}
    assert presets.apply(cfg, value) is True
    assert cfg["brightness"] == 80
    assert cfg["devices"]["k100air"]["brightness"] == 60
    assert presets.matches(cfg, value) is True


def test_apply_unusable_changes_nothing():
    for value in (5, None, {}, {"color": "nope"}):
        cfg = fresh_cfg()
        before = copy.deepcopy(cfg)
        assert presets.apply(cfg, value) is False
        assert cfg == before


def test_round_trip():
    other = {"color": "004DFF", "sync": True, "brightness": 100, "mode": "off",
             "devices": {}, "presets": {}, "active_preset": None}
    snap = presets.snapshot(fresh_cfg())
    assert presets.apply(other, snap) is True
    assert presets.matches(other, presets.snapshot(fresh_cfg())) is True


def test_round_trip_with_odd_brightness():
    for odd in (49.6, 150, -3):
        cfg = fresh_cfg()
        cfg["brightness"] = odd
        cfg["devices"]["k100air"]["brightness"] = odd
        snap = presets.snapshot(cfg)
        assert presets.matches(cfg, snap) is True, odd
        other = {"color": "004DFF", "sync": False, "brightness": 100, "mode": "off",
                 "devices": {}, "presets": {}, "active_preset": None}
        presets.apply(other, snap)
        assert presets.matches(other, snap) is True, odd


def test_snapshot_normalises_brightness():
    cfg = fresh_cfg()
    cfg["brightness"] = 49.6
    cfg["devices"]["k100air"]["brightness"] = 150
    cfg["devices"]["lt100"]["brightness"] = "x"
    snap = presets.snapshot(cfg)
    assert snap["brightness"] == 50
    assert snap["devices"]["k100air"]["brightness"] == 100
    assert snap["devices"]["lt100"]["brightness"] == 100


def test_non_dict_config_device_entry_is_treated_as_empty():
    cfg = fresh_cfg()
    cfg["devices"]["k100air"] = 5
    cfg["sync"] = False
    assert presets.snapshot(cfg)["devices"]["k100air"] == {"color": "FF2000", "brightness": 100}
    preset = {"color": "FF2000", "sync": False, "devices": {"k100air": {"color": "FF2000", "brightness": 100}}}
    assert presets.matches(cfg, preset) is True
    assert presets.apply(cfg, {"color": "FF2000", "devices": {"k100air": {"brightness": 40}}}) is True
    assert cfg["devices"]["k100air"] == {"color": "FF2000", "brightness": 40}


ODD_CFGS = [
    {"color": "FF2000", "sync": True, "brightness": 80, "mode": "off", "devices": {}},
    {"color": "ff2000", "sync": False, "brightness": 49.6, "mode": "colour",
     "devices": {"a": {}, "b": 5, "c": {"color": "#abcdef", "brightness": 150},
                 "d": {"color": 7, "brightness": -3}, "e": {"brightness": True}}},
    {"color": "#00ff40", "sync": 1, "brightness": 10**400, "mode": "off",
     "devices": {"a": {"color": "123456", "brightness": float("nan")}}},
]
ODD_VALUES = [
    "FF2000", "#abcdef", {"color": "abcdef"}, copy.deepcopy(FULL),
    {"color": "8A2BE2", "sync": "yes", "brightness": "x",
     "devices": {"k100air": {"color": "zz", "brightness": 250}, "lt100": "bad"}},
    {"color": "8A2BE2", "sync": False, "brightness": 10**400,
     "devices": {"a": {"brightness": 10**400}, "b": {"color": "#111111", "brightness": 49.6},
                 "new": {}, "c": {"color": None, "brightness": -7.5}}},
    {"color": "8A2BE2", "sync": True, "brightness": float("inf"), "devices": []},
]


def test_matches_snapshot_holds_for_any_config():
    for cfg in ODD_CFGS + [fresh_cfg()]:
        cfg = copy.deepcopy(cfg)
        assert presets.matches(cfg, presets.snapshot(cfg)) is True, cfg


def test_matches_after_apply_holds_for_any_usable_value():
    for base in ODD_CFGS + [fresh_cfg()]:
        for value in ODD_VALUES:
            cfg = copy.deepcopy(base)
            assert presets.apply(cfg, value) is True
            assert presets.matches(cfg, value) is True, (base, value)


def test_matches_old_form():
    cfg = fresh_cfg()
    for value in ("FF2000", "ff2000", "#Ff2000"):
        assert presets.matches(cfg, value) is True
    cfg["sync"] = False
    assert presets.matches(cfg, "FF2000") is False
    cfg["sync"] = True
    assert presets.matches(cfg, "FF2001") is False


def test_matches_full_form_detects_each_difference():
    base = fresh_cfg()
    presets.apply(base, FULL)
    assert presets.matches(base, FULL) is True

    changes = [
        lambda c: c.__setitem__("color", "000000"),
        lambda c: c.__setitem__("sync", True),
        lambda c: c.__setitem__("brightness", 51),
        lambda c: c["devices"]["k100air"].__setitem__("brightness", 11),
        lambda c: c["devices"]["k100air"].__setitem__("color", "333333"),
    ]
    for change in changes:
        cfg = copy.deepcopy(base)
        change(cfg)
        assert presets.matches(cfg, FULL) is False


def test_matches_ignores_device_colours_when_colours_are_locked():
    cfg = fresh_cfg()
    preset = presets.snapshot(cfg)
    cfg["devices"]["k100air"]["color"] = "123456"
    assert presets.matches(cfg, preset) is True
    cfg["devices"]["k100air"]["brightness"] = 61
    assert presets.matches(cfg, preset) is False


def test_matches_ignores_devices_the_preset_does_not_list():
    cfg = fresh_cfg()
    preset = presets.snapshot(cfg)
    cfg["devices"]["newone"] = {"color": "ABCDEF", "brightness": 5}
    assert presets.matches(cfg, preset) is True


def test_matches_treats_a_missing_device_as_default():
    cfg = fresh_cfg()
    cfg["sync"] = False
    preset = presets.snapshot(cfg)
    preset["devices"]["ghost"] = {"color": cfg["color"], "brightness": 100}
    assert presets.matches(cfg, preset) is True
    preset["devices"]["ghost"]["brightness"] = 50
    assert presets.matches(cfg, preset) is False


def test_matches_unusable_is_false():
    cfg = fresh_cfg()
    for value in (5, None, [], {}, {"color": "nope"}, "", True):
        assert presets.matches(cfg, value) is False


def test_label():
    assert presets.label("ff2000") == "#FF2000"
    assert presets.label({"color": "8a2be2"}) == "#8A2BE2"
    assert presets.label(copy.deepcopy(FULL)) == "per-device"
    assert presets.label(5) == "unusable"


def test_shown_brightness():
    cases = [(30.0, 30), (49.6, 50), (250, 100), (-3, 0), ("x", 100), (None, 100), (True, 100),
             (float("nan"), 100), (float("inf"), 100), (10**400, 100)]
    for value, shown in cases:
        result = presets.shown_brightness(value)
        assert result == shown and type(result) is int, value


def test_no_function_raises_on_odd_json_values():
    odd = [None, True, 0, 1.5, "", "x", [], [1], {}, {"color": None},
           {"color": "FF2000", "sync": None, "brightness": [], "devices": []},
           {"color": "FF2000", "devices": {"a": None, "b": [], "c": {"color": [], "brightness": {}}}},
           {"color": "FF2000", "devices": {"d": {"color": "#abcdef", "brightness": 1e308}}},
           {"color": "FF2000", "brightness": 10**400, "devices": {"k100air": {"brightness": 10**400}}},
           {"color": "FF2000", "devices": {"k100air": {"brightness": 10}, "lt100": {}}}]
    for value in odd:
        cfg = fresh_cfg()
        cfg["devices"]["k100air"] = 5          # hand-edited, not a dict
        assert isinstance(presets.is_usable(value), bool)
        assert isinstance(presets.is_full(value), bool)
        assert isinstance(presets.label(value), str)
        assert isinstance(presets.matches(cfg, value), bool)
        assert isinstance(presets.apply(cfg, value), bool)
        assert isinstance(presets.snapshot(cfg), dict)
