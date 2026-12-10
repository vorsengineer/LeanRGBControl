"""The current device layer reproduces every golden recording exactly. Recordings are only read here."""
# The recordings are frozen: the code that made them is gone, so they can never be regenerated.
import json
from pathlib import Path

import pytest

from tests.golden import adapter_new
from tests.golden.runner import run_scenario
from tests.golden.scenarios import SCENARIOS

RECORDINGS = Path(__file__).parent / "golden" / "recordings"


@pytest.mark.parametrize("name", sorted(SCENARIOS))
def test_golden(name, monkeypatch, tmp_path):
    expected = json.loads((RECORDINGS / f"{name}.json").read_text(encoding="utf-8"))
    assert run_scenario(SCENARIOS[name], adapter_new, monkeypatch, tmp_path) == expected


def test_every_scenario_has_a_recording_and_every_recording_a_scenario():
    assert sorted(p.stem for p in RECORDINGS.glob("*.json")) == sorted(SCENARIOS)
    assert [p.name for p in RECORDINGS.iterdir() if p.suffix != ".json"] == []


@pytest.mark.parametrize("step", [["poke", "nobody", "revert"], ["poke", "lnp", "explode"]])
def test_bad_poke_step_fails_instead_of_being_recorded(step, monkeypatch, tmp_path):
    scenario = {"world": [{"name": "lnp", "kind": "lnp"}], "settings": {}, "steps": [step]}
    with pytest.raises(ValueError):
        run_scenario(scenario, object(), monkeypatch, tmp_path)
