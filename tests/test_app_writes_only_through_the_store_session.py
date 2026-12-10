"""Nothing in the app but the store session can write to a stored file of a modern peripheral.

Read from the source with `ast`, over the top-level modules of leanrgbcontrol (the separate survey
and trial tools in onboard/ and storetrial/ are not part of the app and are left out):

- `open_path` is called only in link.py and k100_store.py (not counting the call inside its own
  definition in hidutil.py);
- the stored-file request builders `open_resource`, `handle_length`, `read_handle` of
  wire_bragi.py are not used anywhere but k100_store.py (their definitions not counted);
- outside wire_bragi.py and k100_store.py nothing names the write commands `CMD_WRITE_FIRST`
  or `CMD_WRITE_MORE`, every use of `lighting_packets` is a call whose handle is 0 (a literal 0
  or a module constant bound once to 0), and no literal (list, tuple, bytes, or hex text passed
  to `fromhex`) holds a device ID 08 to 0F followed by command 06 or 07 and handle 01;
- in k100_store.py the only `.write(` calls are the two on `self._device`, one in
  `EffectSession._send` and one in `EffectSession.write`, and the sequence's one call of
  `session.write` (the single write routine itself);
- no module imports `leanrgbcontrol.onboard` or `leanrgbcontrol.storetrial`, nor names them in text.

The checks are also run on small planted sources, to show that each one fails when it should.
"""
import ast
import re
from pathlib import Path

import pytest

import leanrgbcontrol

PACKAGE = Path(leanrgbcontrol.__file__).parent
MODULES = sorted(PACKAGE.glob("*.py"))
STORE = "k100_store.py"
WIRE = "wire_bragi.py"
FILE_REQUESTS = ("open_resource", "handle_length", "read_handle")
WRITE_COMMANDS = ("CMD_WRITE_FIRST", "CMD_WRITE_MORE")
TOOLS = ("onboard", "storetrial")
_WRITE_TO_HANDLE_1 = re.compile(r"0[89a-f]0[67]01")


def _source(name: str) -> str:
    return (PACKAGE / name).read_text(encoding="utf-8")


def _name_of(node) -> str | None:
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        return node.attr
    return None


def _with_parents(tree):
    """Each node with the chain of function and class definitions around it."""
    def walk(node, scope):
        yield node, scope
        inner = scope + (node.name,) if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)) else scope
        for child in ast.iter_child_nodes(node):
            yield from walk(child, inner)
    yield from walk(tree, ())


# The checks, each on one module's source; each returns a list of findings.

def open_path_calls(name: str, source: str) -> list:
    found = []
    for node, scope in _with_parents(ast.parse(source)):
        if isinstance(node, ast.Call) and _name_of(node.func) == "open_path":
            if name == "hidutil.py" and scope == ("open_path",):
                continue                                   # the call inside its own definition
            found.append((name, node.lineno))
    return found


def file_request_uses(name: str, source: str) -> list:
    if name == STORE:
        return []
    found = []
    for node in ast.walk(ast.parse(source)):
        if _name_of(node) in FILE_REQUESTS and not isinstance(node, ast.FunctionDef):
            found.append((name, node.lineno, _name_of(node)))
        if isinstance(node, ast.ImportFrom):
            found += [(name, node.lineno, alias.name) for alias in node.names if alias.name in FILE_REQUESTS]
    return found


def _zero_constants(tree) -> set:
    """Module-level names bound exactly once, to the literal 0."""
    bindings = {}
    for node in ast.walk(tree):
        targets = []
        if isinstance(node, ast.Assign):
            targets = node.targets
        elif isinstance(node, (ast.AugAssign, ast.AnnAssign)):
            targets = [node.target]
        elif isinstance(node, (ast.For, ast.With, ast.NamedExpr)):
            targets = [getattr(node, "target", None)]
        for target in targets:
            for sub in ast.walk(target) if target is not None else ():
                if isinstance(sub, ast.Name):
                    bindings.setdefault(sub.id, []).append(node)
    zero = set()
    for node in tree.body:
        if (isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name)
                and isinstance(node.value, ast.Constant) and node.value.value == 0
                and type(node.value.value) is int and len(bindings[node.targets[0].id]) == 1):
            zero.add(node.targets[0].id)
    return zero


def _is_handle_0(node, zero: set) -> bool:
    if isinstance(node, ast.Constant):
        return type(node.value) is int and node.value == 0
    return isinstance(node, ast.Name) and node.id in zero


def _literal_ints(node) -> list | None:
    if isinstance(node, (ast.List, ast.Tuple)):
        values = [element.value if isinstance(element, ast.Constant) and type(element.value) is int else None
                  for element in node.elts]
        return values
    return None


def _has_write_to_handle_1(values) -> bool:
    return any(a is not None and 0x08 <= a <= 0x0F and b in (0x06, 0x07) and c == 0x01
               for a, b, c in zip(values, values[1:], values[2:]))


def write_packet_forms(name: str, source: str) -> list:
    if name in (STORE, WIRE):
        return []
    tree = ast.parse(source)
    zero = _zero_constants(tree)
    found = []
    calls = {id(node.func): node for node in ast.walk(tree) if isinstance(node, ast.Call)}
    for node in ast.walk(tree):
        label = _name_of(node)
        if label in WRITE_COMMANDS and isinstance(node, (ast.Name, ast.Attribute)):
            found.append((name, node.lineno, label))
        if isinstance(node, ast.ImportFrom):
            found += [(name, node.lineno, alias.name) for alias in node.names
                      if alias.name in WRITE_COMMANDS + ("lighting_packets",)]
        if label == "lighting_packets" and isinstance(node, (ast.Name, ast.Attribute)):
            call = calls.get(id(node))
            handle = None
            if call is not None:
                handle = call.args[1] if len(call.args) > 1 else next(
                    (keyword.value for keyword in call.keywords if keyword.arg == "handle"), None)
            if handle is None or not _is_handle_0(handle, zero):
                found.append((name, node.lineno, "lighting_packets not on handle 0"))
        values = _literal_ints(node)
        if values is not None and _has_write_to_handle_1(values):
            found.append((name, node.lineno, "literal write packet"))
        if isinstance(node, ast.Constant) and isinstance(node.value, bytes) and _has_write_to_handle_1(list(node.value)):
            found.append((name, node.lineno, "literal write packet"))
        if isinstance(node, ast.Call) and _name_of(node.func) == "fromhex":
            for argument in node.args:
                if isinstance(argument, ast.Constant) and isinstance(argument.value, str):
                    text = re.sub(r"\s", "", argument.value).lower()
                    if any(_WRITE_TO_HANDLE_1.match(text, start) for start in range(0, len(text), 2)):
                        found.append((name, node.lineno, "literal write packet"))
    return found


def device_writes(source: str) -> list:
    """(scope, receiver) of every `.write(` call in the module."""
    found = []
    for node, scope in _with_parents(ast.parse(source)):
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "write":
            found.append((scope, ast.unparse(node.func.value)))
    return found


def tool_imports(name: str, source: str) -> list:
    found = []
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Import):
            found += [(name, node.lineno, alias.name) for alias in node.names
                      if alias.name.split(".")[:2] in (["leanrgbcontrol", tool] for tool in TOOLS)]
        elif isinstance(node, ast.ImportFrom):
            parts = node.module.split(".") if node.module else []
            if node.level == 0:
                if not parts or parts[0] != "leanrgbcontrol":
                    continue                               # another package
                parts = parts[1:]
            elif node.level > 1:
                continue                                   # above the package: not ours
            if parts:
                if parts[0] in TOOLS:
                    found.append((name, node.lineno, node.module))
            else:
                found += [(name, node.lineno, alias.name) for alias in node.names if alias.name in TOOLS]
        elif isinstance(node, ast.Constant) and isinstance(node.value, str):
            if any(f"leanrgbcontrol.{tool}" in node.value or f"leanrgbcontrol/{tool}" in node.value for tool in TOOLS):
                found.append((name, node.lineno, "named in text"))
    return found


# The app as it is.

def test_the_app_modules_are_found():
    names = {path.name for path in MODULES}
    assert {STORE, WIRE, "link.py", "hidutil.py", "lights.py", "engine.py"} <= names
    assert not any(path.parent.name in TOOLS for path in MODULES)


def test_open_path_is_called_only_in_link_and_the_store_session():
    calls = [call for path in MODULES for call in open_path_calls(path.name, _source(path.name))]
    assert {name for name, _ in calls} == {"link.py", STORE}


def test_stored_file_requests_are_used_only_in_the_store_session():
    found = [use for path in MODULES for use in file_request_uses(path.name, _source(path.name))]
    assert found == []


def test_no_other_module_builds_a_write_to_handle_1():
    found = [form for path in MODULES for form in write_packet_forms(path.name, _source(path.name))]
    assert found == []


def test_lighting_packets_is_used_only_on_handle_0():
    uses = [path.name for path in MODULES if path.name != WIRE and "lighting_packets" in _source(path.name)]
    assert uses == ["lights.py"]                          # the check above looked at a real call


STORE_WRITES = [
    (("EffectSession", "_send"), "self._device"),     # the plain send (table packets only)
    (("EffectSession", "write"), "self._device"),     # the single write routine
    (("_sequence",), "session"),                      # the sequence's one call of that routine
]


def test_write_is_called_only_by_the_two_device_writes_and_the_one_routine_call():
    assert sorted(device_writes(_source(STORE))) == STORE_WRITES


def test_no_module_imports_the_tools():
    found = [use for path in MODULES for use in tool_imports(path.name, _source(path.name))]
    assert found == []


# Each check fails when it should.

@pytest.mark.parametrize("name, source", [
    ("lights.py", "from leanrgbcontrol import hidutil\nd = hidutil.open_path(p)\n"),
    ("engine.py", "from .hidutil import open_path\nd = open_path(p)\n"),
    ("hidutil.py", "def other(p):\n    return open_path(p)\n"),
])
def test_planted_open_path_is_found(name, source):
    assert open_path_calls(name, source) != []


@pytest.mark.parametrize("source", [
    "from leanrgbcontrol import wire_bragi as bragi\nx = bragi.open_resource(0, 1, 0x6D62)\n",
    "from leanrgbcontrol.wire_bragi import handle_length\n",
    "import leanrgbcontrol.wire_bragi as w\nf = w.read_handle\n",
])
def test_planted_file_request_is_found(source):
    assert file_request_uses("lights.py", source) != []


@pytest.mark.parametrize("source", [
    "x = bragi.lighting_packets(t, 1, frame, n)\n",
    "x = bragi.lighting_packets(t, handle=1, data=frame, out_len=n)\n",
    "HANDLE = 0\nHANDLE = 1\nx = bragi.lighting_packets(t, HANDLE, frame, n)\n",
    "HANDLE = 1\nx = bragi.lighting_packets(t, HANDLE, frame, n)\n",
    "def f(h):\n    return bragi.lighting_packets(t, h, frame, n)\n",
    "send = bragi.lighting_packets\n",
    "packet = [0x08, bragi.CMD_WRITE_FIRST, 0x00]\n",
    "from leanrgbcontrol.wire_bragi import CMD_WRITE_MORE\n",
    "packet = [0x08, 0x06, 0x01, 0x88, 0, 0, 0]\n",
    "packet = (0x09, 0x07, 0x01)\n",
    "packet = [0, 0x08, 0x06, 0x01]\n",
    "packet = b'\\x08\\x06\\x01\\x88'\n",
    "packet = bytes.fromhex('08 06 01 88 00 00 00')\n",
    "packet = bytes.fromhex('0007010F0601')\n",
])
def test_planted_write_to_handle_1_is_found(source):
    assert write_packet_forms("lights.py", source) != []


@pytest.mark.parametrize("source", [
    "HANDLE = 0\nx = bragi.lighting_packets(t, HANDLE, frame, n)\n",
    "x = bragi.lighting_packets(t, 0, frame, n)\n",
    "packet = [0x08, 0x06, 0x00]\n",
    "packet = bytes.fromhex('080600')\n",
    "packet = bytes.fromhex('108060100')\n",
])
def test_writes_to_handle_0_pass(source):
    assert write_packet_forms("lights.py", source) == []


@pytest.mark.parametrize("source", [
    "class EffectSession:\n    def _send(self, p):\n        self._device.write(p)\n"
    "    def write(self, i):\n        self._device.write(i)\n    def ping(self):\n        self._device.write(b'')\n",
    "class EffectSession:\n    def _send(self, p):\n        self._device.write(p)\n"
    "    def write(self, i):\n        self._device.write(i)\n\ndef run(d):\n    d.write(b'')\n",
    "class EffectSession:\n    def _send(self, p):\n        self._device.write(p)\n"
    "    def write(self, i):\n        device = self._device\n        device.write(i)\n",
])
def test_planted_device_write_is_found(source):
    assert sorted(device_writes(source)) != STORE_WRITES


@pytest.mark.parametrize("source", [
    "import leanrgbcontrol.onboard\n",
    "import leanrgbcontrol.storetrial.images as images\n",
    "from leanrgbcontrol import storetrial\n",
    "from leanrgbcontrol.onboard import guard\n",
    "from . import onboard\n",
    "from .storetrial import images\n",
    "from .onboard.guard import check\n",
    "import importlib\nm = importlib.import_module('leanrgbcontrol.storetrial')\n",
])
def test_planted_tool_import_is_found(source):
    assert tool_imports("engine.py", source) != []


@pytest.mark.parametrize("source", [
    "from . import engine\n",
    "import logging\n",
    "mode = 'onboard'\n",
])
def test_ordinary_imports_pass(source):
    assert tool_imports("engine.py", source) == []
