"""N3f round 7: path spelling of a registered config, and a registered config edited after setup (spec: SPEC.md).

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
KEY = "N3F7_KEY"
NEWNAME = "N3F7_NEWNAME"
KEYVAL = "n3f7-key-value-2d3e4f5a6b7c"
NEWVAL = "n3f7-new-name-value-8a9b0c1d2e"
LIT = "n3f7-literal-1a2b3c4d5e6f"
LIT2 = "n3f7-literal-added-later-6f7a8b9c0d"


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
        _mod, gate = make_gate(tmp_path / "run", holder, "real", Shim(), "r7")
    finally:
        holder.undo()
    return gate, cfg_file


def _common():
    if "gate_common" not in sys.modules:
        sys.modules["gate_common"] = load_script(SCRIPTS / "gate_common.py", "gate_common")
    return sys.modules["gate_common"]


def _audit(tmp_path: Path, **fields) -> str:
    log = tmp_path / "r7-audit.jsonl"
    log.unlink(missing_ok=True)
    os.environ["GATE_AUDIT_LOG"] = str(log)
    _common().audit("note", **fields)
    return log.read_text()


def _collect():
    for _ in range(3):
        gc.collect()


# ---- (1) B2a: another spelling of a registered config.json is still registered ----------------------------------------


def _spellings(gate, tmp_path, monkeypatch):
    real = gate.run_dir / "config.json"
    link = tmp_path / "link-to-config.json"
    link.symlink_to(real)
    monkeypatch.chdir(gate.run_dir.parent)
    return {
        "relative": os.path.join(gate.run_dir.name, "config.json"),
        "dotdot": str(gate.run_dir / ".." / gate.run_dir.name / "config.json"),
        "symlink": str(link),
    }


@pytest.mark.parametrize("spelling", ["relative", "dotdot", "symlink"])
def test_another_spelling_of_a_registered_config_is_not_re_read(tmp_path, monkeypatch, spelling):
    gate, cfg_file = _gate(tmp_path, monkeypatch, literal=LIT)
    os.environ["GATE_CONFIG"] = _spellings(gate, tmp_path, monkeypatch)[spelling]
    cfg_file.unlink()  # one of the registered config's SUBAGENT_CONFIG files vanishes
    text = _audit(tmp_path, detail=f"{LIT} {KEYVAL}")  # must not raise
    assert LIT not in text, f"the registered literal was written ({spelling} spelling)"
    assert KEYVAL not in text, f"the registered key value was written ({spelling} spelling)"


# ---- (2) B2b: a registered current config edited after setup is honoured --------------------------------------------


def test_a_key_name_added_to_the_registered_config_json_is_redacted(tmp_path, monkeypatch):
    gate, _cfg = _gate(tmp_path, monkeypatch)
    path = gate.run_dir / "config.json"
    cfg = json.loads(path.read_text())
    cfg["key_names"] = [*cfg["key_names"], NEWNAME]
    path.write_text(json.dumps(cfg))
    os.environ["GATE_CONFIG"] = str(path)
    monkeypatch.setenv(NEWNAME, NEWVAL)
    text = _audit(tmp_path, detail=f"x {NEWVAL} {KEYVAL}")
    assert NEWVAL not in text, "a key name added to the registered config.json after setup is not redacted"
    assert KEYVAL not in text


def test_a_literal_added_to_a_config_file_of_the_registered_gate_is_redacted(tmp_path, monkeypatch):
    gate, cfg_file = _gate(tmp_path, monkeypatch, literal=LIT)
    os.environ["GATE_CONFIG"] = str(gate.run_dir / "config.json")
    cfg_file.write_text(cfg_file.read_text() + _provider("later", LIT2))  # edited after setup
    text = _audit(tmp_path, detail=f"{LIT} {LIT2} {KEYVAL}")  # must not raise because the file changed
    assert LIT2 not in text, "a literal added to a config file after setup is written unredacted"
    assert LIT not in text and KEYVAL not in text


def test_the_edited_literal_is_redacted_through_another_spelling_too(tmp_path, monkeypatch):
    gate, cfg_file = _gate(tmp_path, monkeypatch, literal=LIT)
    os.environ["GATE_CONFIG"] = _spellings(gate, tmp_path, monkeypatch)["dotdot"]
    cfg_file.write_text(cfg_file.read_text() + _provider("later", LIT2))
    text = _audit(tmp_path, detail=f"{LIT2}")
    assert LIT2 not in text


# ---- (3) an unregistered current config that changed or vanished still stops audit -------------------------------------


def _external(tmp_path, monkeypatch):
    import hashlib
    toml = tmp_path / "ext.toml"
    toml.write_text(config_text([KEY]) + _provider("ext", LIT))
    cfg = tmp_path / "ext-config.json"
    cfg.write_text(json.dumps({"dispatch": "real", "key_names": [KEY], "config_paths": [str(toml)],
                               "config_sha256": {str(toml): hashlib.sha256(toml.read_bytes()).hexdigest()}}))
    monkeypatch.setenv("SUBAGENT_CONFIG", str(toml))
    os.environ["GATE_CONFIG"] = str(cfg)  # no Gate in this process registered it
    return toml


def _must_refuse(tmp_path):
    log = tmp_path / "w.jsonl"
    os.environ["GATE_AUDIT_LOG"] = str(log)
    with pytest.raises(Exception):  # noqa: B017,PT011
        _common().audit("note", detail="nothing")
    assert not log.exists() or log.read_text() == "", "audit() wrote under an unverifiable, unregistered config"


def test_an_unregistered_current_config_whose_file_changed_still_stops_audit(tmp_path, monkeypatch):
    toml = _external(tmp_path, monkeypatch)
    toml.write_text(toml.read_text() + _provider("sneak", LIT2))
    _must_refuse(tmp_path)


def test_an_unregistered_current_config_whose_file_vanished_still_stops_audit(tmp_path, monkeypatch):
    toml = _external(tmp_path, monkeypatch)
    toml.unlink()
    _must_refuse(tmp_path)


def test_a_registered_gate_does_not_make_an_unrelated_config_registered(tmp_path, monkeypatch):
    _gate(tmp_path, monkeypatch, literal=LIT)  # some other Gate is registered
    toml = _external(tmp_path, monkeypatch)
    toml.unlink()
    _must_refuse(tmp_path)
