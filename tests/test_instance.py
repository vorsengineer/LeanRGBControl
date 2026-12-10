"""The instance names, the mutex routine and the guard against a second copy.

Every test runs with names of its own (tests/conftest.py); none creates or opens the real ones.
"""
import ast
import threading
import uuid
from ctypes import wintypes
from pathlib import Path

import pytest

from leanrgbcontrol import instance, names, winutil
from tests.conftest import refuse_real_names

PACKAGE = Path(instance.__file__).resolve().parent


def _unique(label):
    return f"Local\\LeanRGBControl-test-{uuid.uuid4().hex}-{label}"


def _assigned(path):
    """{name: literal} of the module-level assignments in `path`, read from the source."""
    tree = ast.parse(path.read_text(encoding="utf-8"))
    return {node.targets[0].id: ast.literal_eval(node.value)
            for node in tree.body if isinstance(node, ast.Assign)}


def _imports(path):
    """Every module an import in `path` names; a relative import counts as '.<module>'."""
    found = set()
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if isinstance(node, ast.Import):
            found.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            module = "." * node.level + (node.module or "")
            found.add(module)
            found.update(f"{module}.{alias.name}" if node.module else f"{module}{alias.name}" for alias in node.names)
    return found


@pytest.fixture
def held(monkeypatch):
    """A fresh list for the handles single_instance keeps; closed after the test."""
    handles = []
    monkeypatch.setattr(winutil, "_held", handles)
    yield handles
    for handle in handles:
        instance.close(handle)


def _event_exists(name):
    handle = winutil._k32.OpenEventW(winutil.EVENT_MODIFY_STATE, False, name)
    if handle:
        instance.close(handle)
    return bool(handle)


# The names

def test_tests_cannot_reach_the_real_instance_names():
    real = _assigned(PACKAGE / "names.py")
    for attribute in ("INSTANCE_MUTEX", "SHOW_EVENT", "COMMAND_MUTEX"):
        assert "-test-" in getattr(names, attribute)
        assert getattr(names, attribute) != real[attribute]
    # Look before calling: were the block ever missing, this must fail here, not open a real box.
    assert winutil._message_box_w.__name__ == "_blocked_message_box"
    with pytest.raises(AssertionError, match="real message box"):
        winutil.message_box("t", "x")
    # The second layer: the kernel calls that take a name refuse the real ones.
    for dll, call in ((instance._kernel32, "CreateMutexW"), (winutil._k32, "CreateMutexW"),
                      (winutil._k32, "CreateEventW"), (winutil._k32, "OpenEventW")):
        assert getattr(getattr(dll, call), "refuses_real_names", False), call
    calls = []
    fake = refuse_real_names(lambda *args: calls.append(args) or 5)
    for attribute in ("INSTANCE_MUTEX", "SHOW_EVENT", "COMMAND_MUTEX"):
        with pytest.raises(AssertionError, match="real instance name"):
            fake(None, False, real[attribute].upper())
    assert calls == []
    assert fake(None, False, names.INSTANCE_MUTEX) == 5


def test_the_instance_names():
    assert _assigned(PACKAGE / "names.py") == {
        "APP_NAME": "LeanRGBControl",
        "PROJECT_URL": "https://github.com/vorsengineer/LeanRGBControl",
        "INSTANCE_MUTEX": r"Local\LeanRGBControl-instance",
        "SHOW_EVENT": r"Local\LeanRGBControl-show",
        "COMMAND_MUTEX": r"Local\LeanRGBControl-command",
        "WINDOW_EXE": "LeanRGBControl.exe",
        "CONSOLE_EXE": "LeanRGBControl-cli.exe",
    }


def test_names_and_instance_load_nothing_of_the_app():
    assert _imports(PACKAGE / "names.py") == set()
    assert _imports(PACKAGE / "instance.py") <= {"ctypes", "ctypes.wintypes"}


# The mutex routine

def test_create_mutex_makes_then_finds():
    name = _unique("mutex")
    kind, handle = instance.create_mutex(name)
    assert kind == instance.MADE and handle
    try:
        assert instance.create_mutex(name) == (instance.EXISTS, None)
    finally:
        instance.close(handle)
    kind, again = instance.create_mutex(name)
    assert kind == instance.MADE and again
    instance.close(again)


def test_the_mutex_descriptor_is_the_narrow_one():
    assert instance._SDDL == "D:(A;;0x1F0001;;;IU)(A;;GA;;;BA)(A;;GA;;;SY)S:(ML;;NW;;;ME)"
    assert ";WD)" not in instance._SDDL and ";LW)" not in instance._SDDL      # not everyone, not a low label


def test_hold_mutex_keeps_the_handle_when_it_exists():
    name = _unique("held")
    kind, mine = instance.create_mutex(name)
    assert kind == instance.MADE and mine
    held = instance.hold_mutex(name)
    assert held
    instance.close(mine)
    try:
        assert instance.create_mutex(name) == (instance.EXISTS, None)       # the held handle keeps it alive
    finally:
        instance.close(held)
    fresh = instance.hold_mutex(_unique("held-fresh"))                        # made: the handle is kept too
    assert fresh
    instance.close(fresh)


def test_hold_mutex_failure_gives_none(monkeypatch):
    monkeypatch.setattr(instance, "_SDDL", "this is not SDDL")
    assert instance.hold_mutex(_unique("held-broken")) is None


@pytest.mark.parametrize("broken", ["descriptor", "handle"])
def test_create_mutex_failure_is_failed(monkeypatch, broken):
    if broken == "descriptor":
        monkeypatch.setattr(instance, "_SDDL", "this is not SDDL")
    else:
        monkeypatch.setattr(instance._kernel32, "CreateMutexW", lambda *args: 0)
    assert instance.create_mutex(_unique("broken")) == (instance.FAILED, None)


# The guard

def test_first_instance_makes_and_holds_this_apps_name_only(monkeypatch, held):
    made = []
    real_create = instance.create_mutex

    def counting_create(name):
        made.append(name)
        return real_create(name)

    monkeypatch.setattr(instance, "create_mutex", counting_create)
    assert winutil.single_instance(None) == (winutil.FIRST, False)
    assert made == [names.INSTANCE_MUTEX]
    assert len(held) == 1
    assert real_create(names.INSTANCE_MUTEX) == (instance.EXISTS, None)
    assert not _event_exists(names.SHOW_EVENT)


_GONE = "OLD" + "_APP"        # built from pieces: a sweep looks for the whole word


def test_there_is_one_kind_of_other_copy():
    assert not hasattr(winutil, _GONE)
    assert not hasattr(names, _GONE + "_NAME")
    assert not hasattr(names, "OLD_INSTANCE_MUTEX")


def test_the_tools_make_and_hold_this_apps_name_only(monkeypatch):
    from leanrgbcontrol.onboard import __main__ as onboard
    from leanrgbcontrol.storetrial import __main__ as storetrial
    made = []
    real_create = instance.create_mutex

    def counting_create(name):
        made.append(name)
        return real_create(name)

    monkeypatch.setattr(instance, "create_mutex", counting_create)
    assert storetrial.Deps().take_mutex is onboard.take_mutex     # the store trial takes the survey's
    release = onboard.take_mutex()
    assert release is not None
    try:
        assert made == [names.INSTANCE_MUTEX]
        assert real_create(names.INSTANCE_MUTEX) == (instance.EXISTS, None)
    finally:
        release()
    kind, handle = real_create(names.INSTANCE_MUTEX)                  # released again
    assert kind == instance.MADE
    instance.close(handle)


def test_second_instance_asks_the_first_to_show(held):
    kind, mutex = instance.create_mutex(names.INSTANCE_MUTEX)
    assert kind == instance.MADE
    event = winutil._k32.CreateEventW(None, False, False, names.SHOW_EVENT)      # auto-reset, not set
    assert event
    try:
        assert winutil.single_instance(lambda: None) == (winutil.SECOND, True)
        assert winutil._k32.WaitForSingleObject(wintypes.HANDLE(event), 0) == 0
        assert held == []
    finally:
        instance.close(event)
        instance.close(mutex)


def test_second_instance_without_a_show_event_says_so(held):
    kind, mutex = instance.create_mutex(names.INSTANCE_MUTEX)
    assert kind == instance.MADE
    try:
        assert winutil.single_instance(lambda: None) == (winutil.SECOND, False)
        assert held == []
    finally:
        instance.close(mutex)


def test_a_first_instance_shows_its_window_each_time_it_is_asked(held):
    asked = threading.Semaphore(0)
    assert winutil.single_instance(asked.release) == (winutil.FIRST, False)
    assert len(held) == 2                                   # the name and the show event
    for _ in range(2):
        event = winutil._k32.OpenEventW(winutil.EVENT_MODIFY_STATE, False, names.SHOW_EVENT)
        assert event
        assert winutil._k32.SetEvent(wintypes.HANDLE(event))
        instance.close(event)
        assert asked.acquire(timeout=5)
    # The listener thread waits on the event for the life of the process; keep its handle open
    # (one event with a name of this test's own) rather than close it under the waiting thread.
    held.pop()


def test_a_copy_without_a_window_does_not_ask_the_first_to_show(held):
    kind, mutex = instance.create_mutex(names.INSTANCE_MUTEX)
    assert kind == instance.MADE
    event = winutil._k32.CreateEventW(None, False, False, names.SHOW_EVENT)      # auto-reset, not set
    assert event
    try:
        assert winutil.single_instance(None) == (winutil.SECOND, False)          # hold: no window of its own
        assert winutil._k32.WaitForSingleObject(wintypes.HANDLE(event), 0) != 0  # still not set
        assert held == []
    finally:
        instance.close(event)
        instance.close(mutex)


def test_the_refusal_box_comes_to_the_front(monkeypatch):
    shown = []
    monkeypatch.setattr(winutil, "_message_box_w", lambda *args: shown.append(args))
    winutil.message_box("The title", "The text")
    assert shown == [(None, "The text", "The title", 0x30 | 0x10000)]      # warning icon, set foreground


def test_the_box_icons_are_the_windows_values():
    assert winutil.MB_ICONWARNING == 0x30
    assert winutil.MB_ICONINFORMATION == 0x40


@pytest.mark.parametrize("icon, flags", [("warning", 0x30 | 0x10000), ("information", 0x40 | 0x10000)])
def test_the_box_takes_a_warning_or_an_information_icon_and_comes_to_the_front(monkeypatch, icon, flags):
    shown = []
    monkeypatch.setattr(winutil, "_message_box_w", lambda *args: shown.append(args))
    winutil.message_box("The title", "The text", icon=0x30 if icon == "warning" else 0x40)
    assert shown == [(None, "The text", "The title", flags)]


@pytest.mark.parametrize("icon", [0x10, 0x20, 0, 0x30 | 0x40])
def test_the_box_refuses_any_other_icon(monkeypatch, icon):
    shown = []
    monkeypatch.setattr(winutil, "_message_box_w", lambda *args: shown.append(args))
    with pytest.raises(ValueError):
        winutil.message_box("The title", "The text", icon=icon)
    assert shown == []


def test_a_second_copy_without_a_show_event_is_not_blamed_on_hold():
    text = winutil.refusal_text(winutil.SECOND)
    assert text == "LeanRGBControl, or one of its tools, is already running. Stop it first."
    assert winutil.refusal_text(winutil.SECOND, hold=False) == text


def test_hold_has_its_own_text_for_a_second_copy():
    assert winutil.refusal_text(winutil.SECOND, hold=True) == "LeanRGBControl is already running. Stop it first."
    unsure = "LeanRGBControl could not check whether another copy is running, and did not start."
    assert winutil.refusal_text(winutil.UNSURE) == unsure
    assert winutil.refusal_text(winutil.UNSURE, hold=True) == unsure


@pytest.mark.parametrize("kind", [winutil.FIRST, "old" + " app", "", None])
def test_there_is_no_refusal_for_any_other_kind(kind):
    for hold in (False, True):
        with pytest.raises(ValueError):
            winutil.refusal_text(kind, hold=hold)


def test_a_name_that_cannot_be_made_is_unsure_not_first(monkeypatch, held):
    asked, closed = [], []

    def fake_create(name):
        asked.append(name)
        return instance.FAILED, None

    monkeypatch.setattr(instance, "create_mutex", fake_create)
    monkeypatch.setattr(instance, "close", closed.append)
    assert winutil.single_instance(lambda: None) == (winutil.UNSURE, False)
    assert asked == [names.INSTANCE_MUTEX]
    assert closed == []
    assert held == []
    assert not _event_exists(names.SHOW_EVENT)
