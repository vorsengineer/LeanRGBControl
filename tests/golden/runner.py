"""Run one golden scenario against a driver adapter and collect what reached the simulated USB bus."""
from tests.golden.usbsim import UsbSim


def _find_light(lights, keys, name):
    key, _, index = name.partition("#")
    matches = [light for light, k in zip(lights, keys) if k == key]
    index = int(index or 0)
    return matches[index] if index < len(matches) else None


def run_scenario(scenario, adapter, monkeypatch, tmp_path):
    sim = UsbSim(scenario["world"])
    sim.install(monkeypatch)
    result = {"lights": [], "steps": []}
    lights, keys = [], []
    for step in scenario["steps"]:
        op, args = step[0], step[1:]
        raised = None
        sim.take_events()
        if op == "poke":
            sim.poke(*args)  # a bad device name or action is a scenario bug: let it fail the test
            result["steps"].append({"step": list(step), "raised": None, "io": sim.take_events()})
            continue
        try:
            if op == "detect":
                lights = adapter.detect(scenario.get("settings", {}), tmp_path)
                result["lights"] = [list(adapter.describe(light)) for light in lights]
                keys = [described[0] for described in result["lights"]]
            else:
                light = _find_light(lights, keys, args[0])
                if light is None:
                    raised = "no such light"
                else:
                    getattr(adapter, op)(light, *args[1:])
        except Exception as exc:
            raised = str(exc)
        result["steps"].append({"step": list(step), "raised": raised, "io": sim.take_events()})
    return result
