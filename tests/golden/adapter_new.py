"""Golden adapter for the current device layer: discovery and the light classes, on their default paths."""
from datetime import datetime
from functools import partial
from unittest import mock

from leanrgbcontrol import k100_store, lights
from leanrgbcontrol.discovery import find_lights
from tests.golden.usbsim import SimViolation, UsbSim

# The scenario's tmp folder (set by detect) and the results of its store_effect steps, for tests.
copy_folder = None
store_results = []


def detect(settings, tmp_path):
    global copy_folder
    copy_folder = tmp_path
    store_results.clear()
    return find_lights(settings)


def describe(light):
    return [light.key, light.label, light.subtitle, light.name]


def set_color(light, rgb):
    light.set_color(rgb)


def set_color_once(light, rgb):
    light.set_color(rgb)
    light.close()


def store(light, rgb):
    light.store(rgb)


def store_rainbow(light):
    light.store_rainbow()


def _no_sleep(seconds):
    """A golden step never waits; the packets would be the same."""


def store_effect(light, intent, rgb=None):
    """One click on the keyboard's Store (as the engine calls it), with a still clock and no sleep.

    A still clock makes every read's time-out the same on every run (on Windows the monotonic
    clock moves in steps of about 16 ms). The store session turns any error into a result, so a
    SimViolation it caught is raised here: such a run fails instead of being recorded.
    """
    run = partial(k100_store.run_effect, clock=lambda: 0.0, sleep=_no_sleep, now=lambda: datetime(2026, 12, 2))
    with mock.patch.object(lights, "run_effect", run):
        result = light.store_effect(intent, rgb=tuple(rgb) if rgb is not None else None, copy_folder=copy_folder)
    store_results.append(result)
    if UsbSim.active is not None and UsbSim.active.violations:
        raise SimViolation("; ".join(UsbSim.active.violations))


def keepalive(light):
    light.keepalive()


def release(light):
    light.release()


def close(light):
    light.close()
