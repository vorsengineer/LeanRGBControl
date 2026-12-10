"""Record a NEW golden scenario from the current code, on the simulator only.

    python tests/golden/record_new.py <scenario>

Runs the scenario of `scenarios.py` through `run_scenario` with `adapter_new` and writes
`recordings/<scenario>.json` in the form of the existing recordings. Existing recordings are
never regenerated: when the file exists the script writes nothing and exits with 1 (2 for a
wrong argument). A recording made this way only freezes what the current code sends; check its
bytes against docs/PROTOCOLS.md (and, for the keyboard's store, tests/test_golden_k100_store.py
does it against the hand-written packet list). Real HID access is blocked while it runs.

Not a test module: pytest does not collect it, and it does nothing when imported.
"""
import json
import sys
import tempfile
from pathlib import Path

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

import pytest  # noqa: E402

from leanrgbcontrol import hidutil  # noqa: E402
from tests.golden import adapter_new  # noqa: E402
from tests.golden.runner import run_scenario  # noqa: E402
from tests.golden.scenarios import SCENARIOS  # noqa: E402

RECORDINGS = Path(__file__).parent / "recordings"


def _blocked(*args, **kwargs):
    raise AssertionError("real HID access while recording")


def record(name: str) -> dict:
    """The recording of scenario `name`, made on the simulator with real HID access blocked."""
    with pytest.MonkeyPatch.context() as patch, tempfile.TemporaryDirectory() as folder:
        patch.setattr(hidutil.hid, "enumerate", _blocked)
        patch.setattr(hidutil.hid, "device", _blocked)
        if hasattr(hidutil.hid, "Device"):
            patch.setattr(hidutil.hid, "Device", _blocked)
        patch.setattr(hidutil, "open_path", _blocked)
        patch.setattr(hidutil, "report_lengths", _blocked)
        return run_scenario(SCENARIOS[name], adapter_new, patch, Path(folder))


def main(argv, recordings: Path = RECORDINGS) -> int:
    if len(argv) != 1:
        print("usage: python tests/golden/record_new.py <scenario>", file=sys.stderr)
        return 2
    name = argv[0]
    if name not in SCENARIOS:
        print(f"no scenario named {name!r} in scenarios.py", file=sys.stderr)
        return 2
    path = Path(recordings) / f"{name}.json"
    if path.exists():
        print(f"{path} exists; an existing recording is never regenerated. Nothing written.", file=sys.stderr)
        return 1
    text = json.dumps(record(name), indent=1, sort_keys=True) + "\n"
    with open(path, "x", encoding="utf-8", newline="\n") as file:      # "x": never replaces a file
        file.write(text)
    print(f"wrote {path}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
