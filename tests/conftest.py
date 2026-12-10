"""Shared fixtures: no test may reach a real USB device, the real app folder, the real instance
names, a real message box or the real registry."""
import uuid

import pytest

from leanrgbcontrol import engine, hidutil, instance, names, winutil

# The real kernel-object names, read before any test patches `names`: the app's own (instance,
# show event, the name running commands hold). A kernel call naming one of them in a test fails.
_REAL_NAMES = frozenset(n.lower() for n in (names.INSTANCE_MUTEX, names.SHOW_EVENT, names.COMMAND_MUTEX))


def _blocked(*args, **kwargs):
    raise AssertionError("real HID access in a test")


def _blocked_message_box(*args, **kwargs):
    raise AssertionError("real message box in a test")


class _NoRegistry:
    """Stands in for the winreg module: every attribute (a call or a constant) raises."""

    def __getattr__(self, name):
        raise AssertionError("real registry access in a test")


def refuse_real_names(call):
    """Wrap a kernel call so that it raises instead of naming a real instance name."""
    def guarded(*args):
        if any(isinstance(a, str) and a.lower() in _REAL_NAMES for a in args):
            raise AssertionError("real instance name in a test")
        return call(*args)
    guarded.refuses_real_names = True
    return guarded


@pytest.fixture(autouse=True)
def block_real_hid(monkeypatch):
    """Replace every hidutil entry point to the hardware; UsbSim.install overrides these afterwards."""
    monkeypatch.setattr(hidutil.hid, "enumerate", _blocked)
    monkeypatch.setattr(hidutil.hid, "device", _blocked)
    if hasattr(hidutil.hid, "Device"):
        monkeypatch.setattr(hidutil.hid, "Device", _blocked)
    monkeypatch.setattr(hidutil, "open_path", _blocked)
    monkeypatch.setattr(hidutil, "report_lengths", _blocked)


@pytest.fixture(autouse=True)
def block_real_registry(monkeypatch):
    """Replace the registry module the Run-value wrappers use; the real Run key of this PC's user is never read or written."""
    monkeypatch.setattr(winutil, "_registry", _NoRegistry())


@pytest.fixture(autouse=True)
def private_app_folder(monkeypatch, tmp_path_factory):
    """Point LOCALAPPDATA at a fresh temporary folder and engine.CONFIG into it, for every test.

    engine.CONFIG is computed once at import from the real LOCALAPPDATA, so setting the variable
    alone is not enough. tmp_path_factory keeps each test's own tmp_path empty.
    """
    base = tmp_path_factory.mktemp("localappdata")
    monkeypatch.setenv("LOCALAPPDATA", str(base))
    monkeypatch.setattr(engine, "CONFIG", engine.default_config_path())


@pytest.fixture(autouse=True)
def private_instance_names(monkeypatch):
    """Give every test instance and event names of its own, and block the real message box.

    The user's own copy of the app may be running on this PC under the real names: a test that
    set its show event would open that copy's window, one that held its mutex would stop it from
    starting. The code reads the names from `names` when it is called. As a second layer, the
    kernel calls that take a name refuse the real ones.
    """
    tag = uuid.uuid4().hex
    monkeypatch.setattr(names, "INSTANCE_MUTEX", f"Local\\LeanRGBControl-test-{tag}-instance")
    monkeypatch.setattr(names, "SHOW_EVENT", f"Local\\LeanRGBControl-test-{tag}-show")
    monkeypatch.setattr(names, "COMMAND_MUTEX", f"Local\\LeanRGBControl-test-{tag}-command")
    monkeypatch.setattr(winutil, "_message_box_w", _blocked_message_box)
    for dll, call in ((instance._kernel32, "CreateMutexW"), (winutil._k32, "CreateMutexW"),
                      (winutil._k32, "CreateEventW"), (winutil._k32, "OpenEventW")):
        monkeypatch.setattr(dll, call, refuse_real_names(getattr(dll, call)))


@pytest.fixture(autouse=True)
def private_command_handles(monkeypatch):
    """A fresh list for the handles of the command name that main holds; closed after each test."""
    from leanrgbcontrol import __main__ as cli
    handles = []
    monkeypatch.setattr(cli, "_command_handles", handles)
    yield handles
    for handle in handles:
        instance.close(handle)
