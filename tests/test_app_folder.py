"""Settings, log, copies and survey output live in one folder, %LOCALAPPDATA%\\LeanRGBControl.

tests/conftest.py points LOCALAPPDATA at a temporary folder for every test and patches
engine.CONFIG, so no test reaches the real profile.
"""
import json
import logging
import os
import sys
from copy import deepcopy
from pathlib import Path

import pytest

from leanrgbcontrol import catalog, discovery, engine

REPO = Path(__file__).resolve().parent.parent


def _under(path, base):
    return Path(path).resolve().is_relative_to(Path(base).resolve())


def _app_folder():
    return Path(os.environ["LOCALAPPDATA"]) / "LeanRGBControl"


def _settings(**changes):
    cfg = deepcopy(engine.DEFAULT_CONFIG)
    cfg.update(changes)
    return cfg


def test_tests_cannot_reach_the_real_settings(tmp_path_factory):
    base = tmp_path_factory.getbasetemp()
    assert _under(os.environ["LOCALAPPDATA"], base)
    assert _under(engine.CONFIG, base)
    assert _under(engine._data_folder(), base)


def test_settings_live_in_the_app_folder():
    module = sys.modules["leanrgbcontrol.engine"]
    assert engine.default_config_path() == _app_folder() / "config.json"
    assert sys.modules["leanrgbcontrol.engine"] is module is engine


def test_save_config_makes_the_folder():
    folder = engine.CONFIG.parent
    assert not folder.exists()
    cfg = _settings(color="FF0000")
    engine.save_config(cfg)
    assert json.loads(engine.CONFIG.read_text(encoding="utf-8")) == cfg
    assert [p.name for p in folder.iterdir()] == ["config.json"]


def test_load_config_without_a_folder_gives_the_defaults():
    assert engine.load_config() == engine.DEFAULT_CONFIG
    assert not engine.CONFIG.parent.exists()


def test_log_goes_to_the_app_folder():
    root = logging.getLogger()
    before, level = list(root.handlers), root.level
    try:
        path = engine.setup_file_logging()
        assert path == _app_folder() / "LeanRGBControl.log"
    finally:
        for handler in root.handlers[:]:
            if handler not in before:
                root.removeHandler(handler)
                handler.close()
        root.setLevel(level)


def test_config_example_matches_the_defaults(monkeypatch, caplog):
    path = REPO / "config.example.json"
    example = json.loads(path.read_text(encoding="utf-8"))
    assert {k: v for k, v in example.items() if k in engine.DEFAULT_CONFIG} == engine.DEFAULT_CONFIG
    assert set(engine.DEFAULT_CONFIG) <= set(example)
    hubs = [p for p in catalog.PRODUCTS if p.leds_setting or p.scale_setting]
    assert hubs
    caplog.set_level(logging.DEBUG)
    for product in hubs:
        for key in (product.leds_setting, product.scale_setting):
            if key:
                assert key in example
        assert discovery.hub_setup(product, example) == (list(product.default_leds), product.default_scale)
    assert [r for r in caplog.records if r.levelno >= logging.WARNING] == []
    monkeypatch.setattr(engine, "CONFIG", path)
    assert engine.load_config() == example


def test_a_settings_file_with_a_byte_order_mark_loads():
    engine.CONFIG.parent.mkdir(parents=True)
    engine.CONFIG.write_bytes(b"\xef\xbb\xbf" + json.dumps({"color": "FF0000"}).encode())
    assert engine.load_config()["color"] == "FF0000"


@pytest.mark.parametrize("bad", [b"{not json", b"[1, 2]", b"\xff\xfe\x00"])
def test_an_unreadable_settings_file_is_moved_aside_not_overwritten(bad):
    engine.CONFIG.parent.mkdir(parents=True)
    engine.CONFIG.write_bytes(bad)
    aside = engine.CONFIG.with_name("config.unreadable.json")
    aside.write_bytes(b"older")
    assert engine.load_config() == engine.DEFAULT_CONFIG
    cfg = _settings(color="00FF40")
    engine.save_config(cfg)
    assert aside.read_bytes() == bad
    assert json.loads(engine.CONFIG.read_text(encoding="utf-8")) == cfg


@pytest.mark.parametrize("existing", [{}, {"color": "FF0000"}])
def test_a_readable_settings_file_is_never_moved_aside(existing):
    # an empty object is readable settings too: "is there but cannot be read" must not become "is empty"
    engine.CONFIG.parent.mkdir(parents=True)
    engine.CONFIG.write_text(json.dumps(existing), encoding="utf-8")
    aside = engine.CONFIG.with_name("config.unreadable.json")
    engine.save_config(_settings(color="00FF40"))
    engine.save_config(_settings(color="0040FF"))
    assert not aside.exists()
    assert json.loads(engine.CONFIG.read_text(encoding="utf-8"))["color"] == "0040FF"


def test_the_unreadable_copy_survives_later_saves():
    engine.CONFIG.parent.mkdir(parents=True)
    engine.CONFIG.write_bytes(b"{not json")
    aside = engine.CONFIG.with_name("config.unreadable.json")
    engine.save_config(_settings(color="00FF40"))
    engine.save_config(_settings(color="0040FF"))
    assert aside.read_bytes() == b"{not json"
    assert json.loads(engine.CONFIG.read_text(encoding="utf-8"))["color"] == "0040FF"


def test_the_app_starts_without_a_log_file_when_the_folder_cannot_be_made(monkeypatch, tmp_path):
    a_file = tmp_path / "a-file"
    a_file.write_bytes(b"")
    monkeypatch.setenv("LOCALAPPDATA", str(a_file))
    root = logging.getLogger()
    before, level = list(root.handlers), root.level
    try:
        assert engine.setup_file_logging() is None
        assert root.handlers == before
    finally:
        for handler in root.handlers[:]:
            if handler not in before:
                root.removeHandler(handler)
                handler.close()
        root.setLevel(level)


def test_the_active_log_file_is_the_one_this_run_set_up(monkeypatch):
    monkeypatch.setattr(engine, "_log_file", None)
    engine.log_path().parent.mkdir(parents=True)
    engine.log_path().write_text("from an earlier run")
    assert engine.active_log_file() is None                 # a log file on disk is not enough
    root = logging.getLogger()
    before, level = list(root.handlers), root.level
    try:
        path = engine.setup_file_logging()
        assert path == engine.log_path()
        assert engine.active_log_file() == path
    finally:
        for handler in root.handlers[:]:
            if handler not in before:
                root.removeHandler(handler)
                handler.close()
        root.setLevel(level)
