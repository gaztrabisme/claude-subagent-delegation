"""N3f round 8: the DeepSeek r7 sweep leaks (spec: SPEC.md).

Real mode stays barred; real-dispatch Gates are only constructed. The tests observe behaviour, not the registry's names."""
from __future__ import annotations

import gc
import json
import os
import sys
from pathlib import Path

import pytest

from ..n1b._util import ORCH
from ..n1b._util import load as load_script
from ..n3._common import Shim, config_text, make_gate, setup_env

SCRIPTS = ORCH.parent
KEY = "N3F8_KEY"
NEWNAME = "N3F8_NEWNAME"
KEYVAL = "n3f8-key-value-2d3e4f5a6b7c"
NEWVAL = "n3f8-new-name-value-8a9b0c1d2e"
LIT = "n3f8-literal-1a2b3c4d5e6f"
LIT2 = "n3f8-literal-added-later-6f7a8b9c0d"


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    """A fresh gate_common (empty registry), and the process GATE_CONFIG put back afterwards."""
    for name in ("gate_common", "gate_dispatch", "gate_activities", "gate_ledger"):
        monkeypatch.delitem(sys.modules, name, raising=False)
    saved = os.environ.get("GATE_CONFIG")
    os.environ.pop("GATE_CONFIG", None)
    setup_env(tmp_path, monkeypatch, {KEY: KEYVAL})
    monkeypatch.delenv(NEWNAME, raising=False)
    yield
    if saved is None:
        os.environ.pop("GATE_CONFIG", None)
    else:
        os.environ["GATE_CONFIG"] = saved


def _provider(name: str, literal: str) -> str:
    return (f'\n[providers.{name}]\ndriver = "claude"\nbase_url = "http://127.0.0.1:1"\nmodel = "m"\n'
            f'api_key = "{literal}"\n')


def _gate(tmp_path, monkeypatch, names=(KEY,), literal=None, cfg_name="g.toml"):
    """A real-dispatch Gate whose config declares `names` (the first two are lanes) and one optional literal."""
    cfg_file = tmp_path / cfg_name
    cfg_file.write_text(config_text(list(names)) + (_provider("lit", literal) if literal else ""))
    monkeypatch.setenv("SUBAGENT_CONFIG", str(cfg_file))
    holder = pytest.MonkeyPatch()
    try:
        _mod, gate = make_gate(tmp_path / "run", holder, "real", Shim(), "r8")
    finally:
        holder.undo()
    return gate, cfg_file


def _common():
    if "gate_common" not in sys.modules:
        sys.modules["gate_common"] = load_script(SCRIPTS / "gate_common.py", "gate_common")
    return sys.modules["gate_common"]


def _audit(tmp_path: Path, **fields) -> str:
    log = tmp_path / "r8-audit.jsonl"
    log.unlink(missing_ok=True)
    os.environ["GATE_AUDIT_LOG"] = str(log)
    _common().audit("note", **fields)
    return log.read_text()


def _collect():
    for _ in range(3):
        gc.collect()


def _provider_env(name: str, env: str, literal: str | None = None) -> str:
    lit = f'api_key = "{literal}"\n' if literal else ""
    return (f'\n[providers.{name}]\ndriver = "claude"\nbase_url = "http://127.0.0.1:1"\nmodel = "m"\n'
            f'api_key_env = "{env}"\n{lit}')


def _edit_registered(gate, **changes):
    """Edit the registered Gate's own config.json after setup and make it the current GATE_CONFIG."""
    path = gate.run_dir / "config.json"
    cfg = json.loads(path.read_text())
    cfg.update(changes)
    path.write_text(json.dumps(cfg))
    os.environ["GATE_CONFIG"] = str(path)
    return cfg


def _hand(tmp_path, monkeypatch, toml_text, name="h", **over):
    """A config.json no Gate registered (no digest map: the legacy shape), pointing at one toml file."""
    toml = tmp_path / f"{name}.toml"
    toml.write_text(config_text([KEY]) + toml_text)
    cfg = {"dispatch": "real", "key_names": [KEY], "config_paths": [str(toml)]}
    cfg.update(over)
    path = tmp_path / f"{name}-config.json"
    path.write_text(json.dumps(cfg))
    monkeypatch.setenv("SUBAGENT_CONFIG", str(toml))
    os.environ["GATE_CONFIG"] = str(path)
    return toml, path


# ---- hard-link and ~ spellings of a registered config (DeepSeek r7 B2a; sweep items 1, 2, 21, 23, 24) -----------


def test_a_hard_link_to_a_registered_config_counts_as_registered(tmp_path, monkeypatch):
    gate, cfg_file = _gate(tmp_path, monkeypatch, literal=LIT)
    link = tmp_path / "hard-config.json"
    os.link(gate.run_dir / "config.json", link)
    os.environ["GATE_CONFIG"] = str(link)
    cfg_file.unlink()
    text = _audit(tmp_path, detail=f"{LIT} {KEYVAL}")  # must not raise
    assert LIT not in text and KEYVAL not in text


def test_a_tilde_spelling_of_a_registered_config_counts_as_registered(tmp_path, monkeypatch):
    gate, cfg_file = _gate(tmp_path, monkeypatch, literal=LIT)
    monkeypatch.setenv("HOME", str(gate.run_dir.parent))
    os.environ["GATE_CONFIG"] = f"~/{gate.run_dir.name}/config.json"
    cfg_file.unlink()
    text = _audit(tmp_path, detail=f"{LIT} {KEYVAL}")  # must not raise
    assert LIT not in text and KEYVAL not in text


# ---- items 4, 5, 7: a registered current config edited after setup -----------------------------------------------


@pytest.mark.parametrize("dispatch", ["fake", None, 0, "absent"])
def test_item4_a_literal_is_redacted_whatever_the_registered_dispatch_says(tmp_path, monkeypatch, dispatch):
    gate, cfg_file = _gate(tmp_path, monkeypatch, literal=LIT)
    cfg = json.loads((gate.run_dir / "config.json").read_text())
    if dispatch == "absent":
        cfg.pop("dispatch")
        _edit_registered(gate)
        (gate.run_dir / "config.json").write_text(json.dumps(cfg))
    else:
        _edit_registered(gate, dispatch=dispatch)
    cfg_file.write_text(cfg_file.read_text() + _provider("later", LIT2))
    text = _audit(tmp_path, detail=f"{LIT2}")
    assert LIT2 not in text, f"a literal is written unredacted when the registered dispatch is {dispatch!r}"


def test_item5_a_string_key_names_is_one_name_in_a_registered_config(tmp_path, monkeypatch):
    gate, _cfg = _gate(tmp_path, monkeypatch)
    _edit_registered(gate, key_names=NEWNAME)
    monkeypatch.setenv(NEWNAME, NEWVAL)
    text = _audit(tmp_path, detail=f"x {NEWVAL}")
    assert NEWVAL not in text, "a string key_names was iterated by character, not read as one name"


def test_item7_a_string_config_paths_is_one_path_in_a_registered_config(tmp_path, monkeypatch):
    gate, cfg_file = _gate(tmp_path, monkeypatch, literal=LIT)
    cfg_file.write_text(cfg_file.read_text() + _provider("later", LIT2))
    _edit_registered(gate, config_paths=str(cfg_file))
    text = _audit(tmp_path, detail=f"{LIT2}")
    assert LIT2 not in text, "a string config_paths was iterated by character, so its file was never read"


# ---- items 10, 26, 27, 28, 22: api_key_env names from the current config files ------------------------------------


def test_item10_a_key_name_in_a_new_config_file_of_a_registered_config(tmp_path, monkeypatch):
    gate, cfg_file = _gate(tmp_path, monkeypatch)
    extra = tmp_path / "extra.toml"
    extra.write_text(_provider_env("extra", NEWNAME))
    _edit_registered(gate, config_paths=[str(cfg_file), str(extra)])
    monkeypatch.setenv(NEWNAME, NEWVAL)
    assert NEWVAL not in _audit(tmp_path, detail=f"x {NEWVAL}"), "a key name from a new config file is not resolved"


def test_item26_a_key_name_added_in_place_to_a_config_file_of_a_registered_config(tmp_path, monkeypatch):
    gate, cfg_file = _gate(tmp_path, monkeypatch)
    os.environ["GATE_CONFIG"] = str(gate.run_dir / "config.json")
    cfg_file.write_text(cfg_file.read_text() + _provider_env("later", NEWNAME))
    monkeypatch.setenv(NEWNAME, NEWVAL)
    assert NEWVAL not in _audit(tmp_path, detail=f"x {NEWVAL}"), "an api_key_env added in place is not resolved"


def test_item27_a_new_key_name_beside_a_short_literal_is_still_redacted(tmp_path, monkeypatch):
    gate, cfg_file = _gate(tmp_path, monkeypatch)
    os.environ["GATE_CONFIG"] = str(gate.run_dir / "config.json")
    cfg_file.write_text(cfg_file.read_text() + _provider_env("later", NEWNAME, literal="ab"))
    monkeypatch.setenv(NEWNAME, NEWVAL)
    assert NEWVAL not in _audit(tmp_path, detail=f"x {NEWVAL}"), "the key name was dropped with its short literal"


def test_item28_a_key_name_seen_in_a_config_file_stays_redacted_after_the_file_is_deleted(tmp_path, monkeypatch):
    # NOTE for the builder: this needs the names read from a current config to outlive the file (a stateful fix).
    gate, cfg_file = _gate(tmp_path, monkeypatch)
    os.environ["GATE_CONFIG"] = str(gate.run_dir / "config.json")
    cfg_file.write_text(cfg_file.read_text() + _provider_env("later", NEWNAME))
    monkeypatch.setenv(NEWNAME, NEWVAL)
    assert NEWVAL not in _audit(tmp_path, detail=f"x {NEWVAL}")
    cfg_file.unlink()
    assert NEWVAL not in _audit(tmp_path, detail=f"y {NEWVAL}"), "the name was forgotten when its file vanished"


@pytest.mark.parametrize("how", ["hard_link", "tilde"])
def test_item22_a_spelled_registered_config_without_a_digest_is_edited_after_setup(tmp_path, monkeypatch, how):
    gate, cfg_file = _gate(tmp_path, monkeypatch, literal=LIT)
    real = gate.run_dir / "config.json"
    cfg = json.loads(real.read_text())
    cfg.pop("config_sha256", None)
    cfg["dispatch"] = "fake"
    real.write_text(json.dumps(cfg))
    if how == "hard_link":
        spelled = tmp_path / "hard22.json"
        os.link(real, spelled)
        os.environ["GATE_CONFIG"] = str(spelled)
    else:
        monkeypatch.setenv("HOME", str(gate.run_dir.parent))
        os.environ["GATE_CONFIG"] = f"~/{gate.run_dir.name}/config.json"
    cfg_file.write_text(cfg_file.read_text() + _provider("later", LIT2) + _provider_env("viaenv", NEWNAME))
    monkeypatch.setenv(NEWNAME, NEWVAL)
    text = _audit(tmp_path, detail=f"{LIT2} {NEWVAL}")
    assert LIT2 not in text and NEWVAL not in text


# ---- items 16, 17, 19, 20: an unregistered current config ---------------------------------------------------------


@pytest.mark.parametrize("dispatch", ["fake", None, "absent"])
def test_item16_an_unregistered_configs_literal_is_redacted_whatever_its_dispatch(tmp_path, monkeypatch, dispatch):
    over = {} if dispatch != "absent" else {}
    _toml, path = _hand(tmp_path, monkeypatch, _provider("lit", LIT), **over)
    cfg = json.loads(path.read_text())
    if dispatch == "absent":
        cfg.pop("dispatch")
    else:
        cfg["dispatch"] = dispatch
    path.write_text(json.dumps(cfg))
    assert LIT not in _audit(tmp_path, detail=f"x {LIT}"), f"a literal is written when dispatch is {dispatch!r}"


def test_item17_an_unregistered_configs_new_key_name_is_resolved(tmp_path, monkeypatch):
    _hand(tmp_path, monkeypatch, _provider_env("viaenv", NEWNAME))
    monkeypatch.setenv(NEWNAME, NEWVAL)
    assert NEWVAL not in _audit(tmp_path, detail=f"x {NEWVAL}"), "an api_key_env of the current config is not resolved"


def test_item19_an_unregistered_string_config_paths_is_one_path(tmp_path, monkeypatch):
    toml, path = _hand(tmp_path, monkeypatch, _provider("lit", LIT))
    cfg = json.loads(path.read_text())
    cfg["config_paths"] = str(toml)
    path.write_text(json.dumps(cfg))
    assert LIT not in _audit(tmp_path, detail=f"x {LIT}"), "a string config_paths was iterated by character"


def test_item20_an_unregistered_string_key_names_is_one_name(tmp_path, monkeypatch):
    _toml, path = _hand(tmp_path, monkeypatch, "")
    cfg = json.loads(path.read_text())
    cfg["key_names"] = NEWNAME
    path.write_text(json.dumps(cfg))
    monkeypatch.setenv(NEWNAME, NEWVAL)
    assert NEWVAL not in _audit(tmp_path, detail=f"x {NEWVAL}"), "a string key_names was iterated by character"


# ---- items 15, 30: the stale-mtime cache does not hide an edit -----------------------------------------------------


def _same_mtime_edit(path: Path, mutate):
    before = path.stat().st_mtime_ns
    mutate()
    os.utime(path, ns=(before, before))


def test_item15_a_key_name_added_to_an_unregistered_config_json_at_the_same_mtime(tmp_path, monkeypatch):
    _toml, path = _hand(tmp_path, monkeypatch, "")
    _audit(tmp_path, detail="warm the cache")

    def mutate():
        cfg = json.loads(path.read_text())
        cfg["key_names"] = [KEY, NEWNAME]
        path.write_text(json.dumps(cfg))
    _same_mtime_edit(path, mutate)
    monkeypatch.setenv(NEWNAME, NEWVAL)
    assert NEWVAL not in _audit(tmp_path, detail=f"x {NEWVAL}"), "a same-mtime edit of config.json was served stale"


def test_item15_a_literal_added_to_a_config_file_of_an_unregistered_config(tmp_path, monkeypatch):
    toml, _path = _hand(tmp_path, monkeypatch, _provider("lit", LIT))
    _audit(tmp_path, detail="warm the cache")
    toml.write_text(toml.read_text() + _provider("later", LIT2))  # config.json itself is unchanged
    assert LIT2 not in _audit(tmp_path, detail=f"x {LIT2}"), "an edit of a listed config file was hidden by the cache"


def test_item30_dispatch_flipped_to_real_at_the_same_mtime_is_seen(tmp_path, monkeypatch):
    toml, path = _hand(tmp_path, monkeypatch, _provider("lit", LIT), dispatch="fake")
    _audit(tmp_path, detail="warm the cache")

    def mutate():
        cfg = json.loads(path.read_text())
        cfg["dispatch"] = "real"
        path.write_text(json.dumps(cfg))
    _same_mtime_edit(path, mutate)
    assert LIT not in _audit(tmp_path, detail=f"x {LIT}"), "the cache kept the fake-dispatch answer"
