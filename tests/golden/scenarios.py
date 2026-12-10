"""Golden scenarios: a simulated world, optional config.json settings, and the steps to run.

"Each" in a scenario means every light the world could expose, in detection order, including
lights that the world is meant NOT to produce (for example a receiver child that is also cabled);
the runner records `"no such light"` for those, so a driver that does produce them shows up as a diff.
"""
A = [255, 32, 0]
B = [0, 77, 255]
YELLOW = [255, 255, 0]

KB = {"name": "kb", "kind": "k100air"}
MOUSE = {"name": "mouse", "kind": "ironclaw"}
PAD = {"name": "pad", "kind": "mm800"}
LNP = {"name": "lnp", "kind": "lnp"}
LT100 = {"name": "lt100", "kind": "lt100"}

DESK_WORLD = [KB, MOUSE, {"name": "receiver", "kind": "receiver", "children": {}}, PAD, LNP, LT100]
DESK_LIGHTS = ["k100air", "ironclaw", "mm800", "lnp", "lt100"]


def each(op, lights, *args):
    return [[op, light, *args] for light in lights]


def with_opts(device, **opts):
    return {**device, **opts}


def receiver(children, **opts):
    return {"name": "receiver", "kind": "receiver", "children": children, **opts}


SCENARIOS = {
    "desk": {
        "world": DESK_WORLD,
        "settings": {},
        "steps": [
            ["detect"],
            *each("set_color", DESK_LIGHTS, A),
            *each("keepalive", DESK_LIGHTS),
            ["poke", "kb", "revert"],
            ["keepalive", "k100air"],
            ["poke", "mouse", "revert"],
            ["keepalive", "ironclaw"],
            *each("set_color", DESK_LIGHTS, B),
            *each("release", DESK_LIGHTS),
            *each("close", DESK_LIGHTS),
        ],
    },
    "oneshot": {
        "world": DESK_WORLD,
        "settings": {},
        "steps": [["detect"], *each("set_color_once", DESK_LIGHTS, A), *each("release", DESK_LIGHTS)],
    },
    "keepalive_first": {
        "world": DESK_WORLD,
        "settings": {},
        "steps": [["detect"], *each("keepalive", DESK_LIGHTS)],
    },
    "receiver_children": {
        "world": [receiver({1: {"pid": 0x1BAB, "per_led_endpoint": True}, 2: {"pid": 0x1B66},
                            3: {"pid": 0x9999}, 4: {"pid": None}, 5: {"pid": 0x2B32}})],
        "settings": {},
        "steps": [
            ["detect"],
            *each("set_color", ["k100air-wl", "ironclaw-wl", "ironclaw-wl#1"], A),
            ["poke", "receiver", "revert:1"],
            *each("keepalive", ["k100air-wl", "ironclaw-wl", "ironclaw-wl#1"]),
            *each("release", ["k100air-wl", "ironclaw-wl", "ironclaw-wl#1"]),
        ],
    },
    "cable_beats_receiver": {
        "world": [KB, receiver({1: {"pid": 0x1BAB}, 2: {"pid": 0x1B4C}})],
        "settings": {},
        "steps": [["detect"], *each("set_color", ["k100air", "k100air-wl", "ironclaw-wl"], A)],
    },
    "receiver_silent": {
        "world": [MOUSE, receiver({}, silent=True)],
        "settings": {},
        "steps": [["detect"], *each("set_color", ["ironclaw"], A)],
    },
    "bragi_stuck": {
        "world": [with_opts(KB, stuck_hardware=True)],
        "settings": {},
        "steps": [["detect"], ["set_color", "k100air", A], ["keepalive", "k100air"]],
    },
    "child_stuck": {
        "world": [receiver({1: {"pid": 0x1BAB, "stuck_hardware": True}})],
        "settings": {},
        "steps": [["detect"], ["set_color", "k100air-wl", A]],
    },
    "no_endpoint": {
        "world": [with_opts(MOUSE, endpoints=[])],
        "settings": {},
        "steps": [["detect"], ["set_color", "ironclaw", A]],
    },
    "write_rejected": {
        "world": [with_opts(KB, reject_write_at=1), receiver({1: {"pid": 0x1BAB, "reject_write_at": 3}})],
        "settings": {},
        "steps": [["detect"], *each("set_color", ["k100air", "k100air-wl"], A)],
    },
    "stream_rejected": {
        "world": [receiver({1: {"pid": 0x1BAB, "per_led_endpoint": True, "reject_write_at": 3}})],
        "settings": {},
        "steps": [["detect"], ["set_color", "k100air-wl", A], ["keepalive", "k100air-wl"]],
    },
    "child_no_endpoint_fallback": {
        "world": [receiver({1: {"pid": 0x1B66}})],
        "settings": {},
        "steps": [["detect"], ["set_color", "ironclaw-wl", A], ["poke", "receiver", "revert:1"],
                  ["keepalive", "ironclaw-wl"], ["release", "ironclaw-wl"]],
    },
    "bragi_silent": {
        "world": [KB, MOUSE],
        "settings": {},
        "steps": [
            ["detect"],
            *each("set_color", ["k100air", "ironclaw"], A),
            ["poke", "kb", "silence"],
            ["poke", "mouse", "silence"],
            *each("keepalive", ["k100air", "ironclaw"]),
            *each("set_color", ["k100air", "ironclaw"], B),
            *each("release", ["k100air", "ironclaw"]),
        ],
    },
    "unknown_report_length": {
        "world": [with_opts(MOUSE, report_lengths=(0, 0)), with_opts(LNP, report_lengths=(0, 0)),
                  with_opts(PAD, report_lengths=(0, 0))],
        "settings": {},
        "steps": [["detect"], *each("set_color", ["ironclaw", "mm800", "lnp"], A),
                  *each("release", ["ironclaw", "mm800", "lnp"])],
    },
    "hub_settings_single": {
        "world": [LNP, LT100],
        "settings": {"lighting_node_pro_leds": 60, "lt100_leds": 300, "lt100_brightness": 1.0},
        "steps": [["detect"], *each("set_color", ["lnp", "lt100"], A), *each("keepalive", ["lnp", "lt100"]),
                  *each("release", ["lnp", "lt100"])],
    },
    "hub_settings_list": {
        "world": [LNP, LT100],
        "settings": {"lighting_node_pro_leds": [0, 250], "lt100_leds": 27, "lt100_brightness": 2},
        "steps": [["detect"], *each("set_color", ["lnp", "lt100"], A), *each("release", ["lnp", "lt100"])],
    },
    "hub_settings_dim": {
        "world": [LT100],
        "settings": {"lt100_brightness": -1},
        "steps": [["detect"], ["set_color", "lt100", A]],
    },
    "hub_silent": {
        "world": [with_opts(LNP, silent=True)],
        "settings": {},
        "steps": [["detect"], ["set_color", "lnp", A], ["keepalive", "lnp"], ["close", "lnp"]],
    },
    "hub_write_fails": {
        "world": [LT100],
        "settings": {},
        "steps": [["detect"], ["set_color", "lt100", A], ["poke", "lt100", "fail_writes"], ["keepalive", "lt100"],
                  ["set_color", "lt100", B], ["release", "lt100"]],
    },
    "hub_reopen": {
        "world": [LNP],
        "settings": {},
        "steps": [["detect"], ["set_color", "lnp", A], ["close", "lnp"], ["keepalive", "lnp"], ["release", "lnp"]],
    },
    "pad_write_fails": {
        "world": [with_opts(PAD, fail_writes=True)],
        "settings": {},
        "steps": [["detect"], ["set_color", "mm800", A], ["release", "mm800"]],
    },
    "two_hubs": {
        "world": [{"name": "lnp1", "kind": "lnp"}, {"name": "lnp2", "kind": "lnp"}],
        "settings": {},
        "steps": [["detect"], *each("set_color", ["lnp", "lnp#1"], A), *each("release", ["lnp", "lnp#1"])],
    },
    "empty": {
        "world": [],
        "settings": {},
        "steps": [["detect"]],
    },
    "bragi_write_fails": {
        "world": [with_opts(KB, fail_writes=True)],
        "settings": {},
        "steps": [["detect"], ["set_color", "k100air", A], ["keepalive", "k100air"], ["release", "k100air"]],
    },
    "receiver_stuck": {
        "world": [receiver({1: {"pid": 0x1BAB, "per_led_endpoint": True}}, stuck_hardware=True)],
        "settings": {},
        "steps": [["detect"], ["set_color", "k100air-wl", A]],
    },
    "receiver_reverted": {
        "world": [receiver({1: {"pid": 0x1B66}})],
        "settings": {},
        "steps": [["detect"], ["set_color", "ironclaw-wl", A], ["poke", "receiver", "revert"],
                  ["keepalive", "ironclaw-wl"]],
    },
    "cable_hides_other_ids": {
        "world": [MOUSE, receiver({1: {"pid": 0x1B66}, 2: {"pid": 0x2B32},
                                   3: {"pid": 0x1BAB, "per_led_endpoint": True}})],
        "settings": {},
        "steps": [["detect"], *each("set_color", ["ironclaw", "ironclaw-wl", "k100air-wl"], A)],
    },
    "order": {
        "world": [LT100, LNP, PAD, receiver({1: {"pid": 0x1B66}}), KB],
        "settings": {},
        "steps": [["detect"]],
    },
    "cable_wrong_id": {
        "world": [{"name": "mouse_1b66", "kind": "ironclaw", "pid": 0x1B66},
                  {"name": "mouse_2b32", "kind": "ironclaw", "pid": 0x2B32}],
        "settings": {},
        "steps": [["detect"]],
    },
    "receiver_open_fails": {
        "world": [MOUSE, receiver({1: {"pid": 0x1BAB}}, open_fails=True), LNP],
        "settings": {},
        "steps": [["detect"], *each("set_color", ["ironclaw", "lnp"], A)],
    },
    "unplugged": {
        "world": [KB, MOUSE, LNP, PAD],
        "settings": {},
        "steps": [
            ["detect"],
            *each("set_color", ["k100air", "ironclaw", "mm800", "lnp"], A),
            ["close", "lnp"],
            *[["poke", name, "unplug"] for name in ("kb", "mouse", "lnp", "pad")],
            ["keepalive", "k100air"],
            ["keepalive", "ironclaw"],
            ["keepalive", "lnp"],
            ["set_color", "mm800", A],
            ["release", "k100air"],
            ["release", "lnp"],
        ],
    },
    "ignored_statuses": {
        "world": [with_opts(MOUSE, reject_set_prop=[0x02], reject_ping=True)],
        "settings": {},
        "steps": [["detect"], ["set_color", "ironclaw", A], ["keepalive", "ironclaw"]],
    },
    "mode_write_rejected": {
        "world": [with_opts(KB, reject_set_prop=[0x03])],
        "settings": {},
        "steps": [["detect"], ["set_color", "k100air", A]],
    },
    "hub_one_channel_list": {
        "world": [LNP],
        "settings": {"lighting_node_pro_leds": [60]},
        "steps": [["detect"], ["set_color", "lnp", A], ["keepalive", "lnp"], ["release", "lnp"]],
    },
    "hub_packet_too_big": {
        "world": [with_opts(LNP, report_lengths=(17, 33))],
        "settings": {},
        "steps": [["detect"], ["set_color", "lnp", A]],
    },
    "hub_unplugged_while_open": {
        "world": [LT100],
        "settings": {},
        "steps": [["detect"], ["set_color", "lt100", A], ["poke", "lt100", "unplug"], ["keepalive", "lt100"],
                  ["release", "lt100"]],
    },
    "hub_store": {
        "world": [LNP, LT100],
        "settings": {},
        "steps": [["detect"], *each("set_color", ["lnp", "lt100"], A), ["store", "lnp", [0, 255, 0]],
                  ["store_rainbow", "lt100"], *each("keepalive", ["lnp", "lt100"]),
                  *each("set_color", ["lnp", "lt100"], B), *each("release", ["lnp", "lt100"])],
    },
    # The keyboard's Store as the engine runs it: the store, then the put-back (release, set_color).
    # Recorded from the code that has the store; tests/test_golden_k100_store.py checks the packets
    # against the hand-written list of tests/test_k100_store.py.
    "k100air_store": {
        "world": [KB],
        "settings": {},
        "steps": [["detect"], ["set_color", "k100air", YELLOW], ["store_effect", "k100air", "static", YELLOW],
                  ["release", "k100air"], ["set_color", "k100air", YELLOW]],
    },
    "k100air_store_refused_firmware": {
        "world": [with_opts(KB, firmware="050D5200")],
        "settings": {},
        "steps": [["detect"], ["set_color", "k100air", YELLOW], ["store_effect", "k100air", "static", YELLOW],
                  ["release", "k100air"], ["set_color", "k100air", YELLOW]],
    },
}
