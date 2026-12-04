"""N3f round 6: the registry keeps key NAMES, and a registered current config is not re-read (spec: SPEC.md).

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
KEY, KEY2, KEY3 = "N3F6_KEY", "N3F6_KEY2", "N3F6_NONLANE"  # the first two are lane providers, the third is not
KEYVAL = "n3f6-key-value-2d3e4f5a6b7c"
LATE1, LATE2, LATE3 = "n3f6-late-one-8a9b0c1d2e", "n3f6-late-two-3f4a5b6c7d", "n3f6-late-three-9e0f1a2b3c"
EARLY3 = "n3f6-nonlane-early-4b5c6d7e8f"
LIT = "n3f6-literal-1a2b3c4d5e6f"


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    """A fresh gate_common (empty registry), and the process GATE_CONFIG put back afterwards."""
    for name in ("gate_common", "gate_dispatch", "gate_activities", "gate_ledger"):
        monkeypatch.delitem(sys.modules, name, raising=False)
    saved = os.environ.get("GATE_CONFIG")
    os.environ.pop("GATE_CONFIG", None)
    setup_env(tmp_path, monkeypatch, {KEY: KEYVAL})
    for name in (KEY2, KEY3):
        monkeypatch.delenv(name, raising=False)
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
        _mod, gate = make_gate(tmp_path / "run", holder, "real", Shim(), "r6")
    finally:
        holder.undo()
    return gate, cfg_file


def _common():
    if "gate_common" not in sys.modules:
        sys.modules["gate_common"] = load_script(SCRIPTS / "gate_common.py", "gate_common")
    return sys.modules["gate_common"]


def _audit(tmp_path: Path, **fields) -> str:
    log = tmp_path / "r6-audit.jsonl"
    log.unlink(missing_ok=True)
    os.environ["GATE_AUDIT_LOG"] = str(log)
    _common().audit("note", **fields)
    return log.read_text()


def _collect():
    for _ in range(3):
        gc.collect()


# ---- (1) B1: registered key names are resolved on every call ----------------------------------------------------


def test_a_value_changed_after_gate_setup_is_redacted(tmp_path, monkeypatch):
    gate, _cfg = _gate(tmp_path, monkeypatch)
    monkeypatch.setenv(KEY, LATE1)  # the same registered name, a new value
    text = _audit(tmp_path, detail=f"old {KEYVAL} new {LATE1}")
    assert LATE1 not in text, "a key value set after Gate setup is written unredacted"
    assert KEYVAL not in text
    assert gate.run_dir.exists()


def test_a_declared_lane_key_unset_at_setup_and_set_later_is_redacted(tmp_path, monkeypatch):
    gate, _cfg = _gate(tmp_path, monkeypatch, names=(KEY, KEY2))
    monkeypatch.setenv(KEY2, LATE2)
    text = _audit(tmp_path, detail=f"x {LATE2}")
    assert LATE2 not in text, "a declared key that was unset at Gate setup is unredacted once it is set"
    assert gate.run_dir.exists()


def test_a_non_lane_key_name_declared_in_the_config_is_redacted(tmp_path, monkeypatch):
    monkeypatch.setenv(KEY3, EARLY3)  # set before the Gate: declared in the config, not a lane key
    gate, _cfg = _gate(tmp_path, monkeypatch, names=(KEY, KEY2, KEY3))
    text = _audit(tmp_path, detail=f"x {EARLY3}")
    assert EARLY3 not in text, "a non-lane key value declared in the config is written unredacted"
    monkeypatch.setenv(KEY3, LATE3)  # and one set later
    text = _audit(tmp_path, detail=f"y {LATE3}")
    assert LATE3 not in text, "a non-lane key value set after Gate setup is written unredacted"
    assert gate.run_dir.exists()


def test_a_collected_gates_key_name_still_redacts_a_later_value(tmp_path, monkeypatch):
    gate, _cfg = _gate(tmp_path, monkeypatch, names=(KEY, KEY2))
    del gate
    _collect()
    monkeypatch.setenv(KEY2, LATE2)
    monkeypatch.setenv(KEY, LATE1)
    text = _audit(tmp_path, detail=f"{LATE1} {LATE2}")
    assert LATE1 not in text and LATE2 not in text, "a collected Gate's key names stopped redacting new values"


def test_an_unset_registered_name_adds_nothing_and_does_not_fail(tmp_path, monkeypatch):
    _gate(tmp_path, monkeypatch, names=(KEY, KEY2))
    text = _audit(tmp_path, detail="plain text with no secret")  # KEY2 is unset: no empty string may be registered
    assert "plain text with no secret" in text, "an unset registered name redacted ordinary text"
    monkeypatch.setenv(KEY, "")
    assert "plain" in _audit(tmp_path, detail="plain")


# ---- (2) B2: a registered current config is not re-read ---------------------------------------------------------


def test_deleting_a_config_file_of_the_current_registered_gate_does_not_stop_audit(tmp_path, monkeypatch):
    gate, cfg_file = _gate(tmp_path, monkeypatch, literal=LIT)
    os.environ["GATE_CONFIG"] = str(gate.run_dir / "config.json")  # the harness points at the Gate's own config
    cfg_file.unlink()  # one of its SUBAGENT_CONFIG files vanishes
    text = _audit(tmp_path, detail=f"{LIT} {KEYVAL}")  # must not raise
    assert LIT not in text, "the registered literal was written after its config file vanished"
    assert KEYVAL not in text, "the registered key value was written after its config file vanished"
    assert os.environ["GATE_CONFIG"] == str(gate.run_dir / "config.json")


def test_a_value_changed_after_the_config_file_vanished_is_still_redacted(tmp_path, monkeypatch):
    gate, cfg_file = _gate(tmp_path, monkeypatch, literal=LIT)
    os.environ["GATE_CONFIG"] = str(gate.run_dir / "config.json")
    cfg_file.unlink()
    monkeypatch.setenv(KEY, LATE1)
    text = _audit(tmp_path, detail=f"{LIT} {LATE1}")
    assert LIT not in text and LATE1 not in text


def test_an_unregistered_current_config_with_a_deleted_file_still_stops_audit(tmp_path, monkeypatch):
    import hashlib
    toml = tmp_path / "ext.toml"
    toml.write_text(config_text([KEY]) + _provider("ext", LIT))
    cfg = tmp_path / "ext-config.json"
    cfg.write_text(json.dumps({"dispatch": "real", "key_names": [KEY], "config_paths": [str(toml)],
                               "config_sha256": {str(toml): hashlib.sha256(toml.read_bytes()).hexdigest()}}))
    monkeypatch.setenv("SUBAGENT_CONFIG", str(toml))
    os.environ["GATE_CONFIG"] = str(cfg)  # no Gate in this process registered it
    toml.unlink()
    log = tmp_path / "w.jsonl"
    os.environ["GATE_AUDIT_LOG"] = str(log)
    with pytest.raises(Exception):  # noqa: B017,PT011
        _common().audit("note", detail="nothing")
    assert not log.exists() or log.read_text() == "", "audit() wrote under an unreadable, unregistered config"


# ---- (3) r5 behaviours still hold -------------------------------------------------------------------------------


def test_a_collected_gates_literal_is_still_redacted(tmp_path, monkeypatch):
    gate, _cfg = _gate(tmp_path, monkeypatch, literal=LIT)
    del gate
    _collect()
    text = _audit(tmp_path, detail=f"{LIT} {KEYVAL}")
    assert LIT not in text and KEYVAL not in text


def test_a_deleted_current_gate_config_json_still_stops_audit(tmp_path, monkeypatch):
    gate, _cfg = _gate(tmp_path, monkeypatch, literal=LIT)
    path = gate.run_dir / "config.json"
    os.environ["GATE_CONFIG"] = str(path)
    path.unlink()
    log = tmp_path / "w2.jsonl"
    os.environ["GATE_AUDIT_LOG"] = str(log)
    with pytest.raises(Exception):  # noqa: B017,PT011
        _common().audit("note", detail="nothing")
    assert not log.exists() or log.read_text() == ""


def test_the_parents_gate_config_is_still_untouched(tmp_path, monkeypatch):
    gate, _cfg = _gate(tmp_path, monkeypatch)
    assert "GATE_CONFIG" not in os.environ
    assert gate.env["GATE_CONFIG"] == str(gate.run_dir / "config.json")
