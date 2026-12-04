"""N3f round 4: secret_values() redacts with the union of every config it may need (spec: SPEC.md)."""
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
KEY = "N3F4_KEY"
KEYVAL = "n3f4-key-value-3c4d5e6f7a8b"
LIT_A, LIT_B = "n3f4-literal-A-1a2b3c4d5e", "n3f4-literal-B-6f7a8b9c0d"
VAL_A, VAL_B, VAL_X = "n3f4-env-A-9d8c7b6a5f", "n3f4-env-B-4e3d2c1b0a", "n3f4-env-X-5a6b7c8d9e"


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    """A fresh gate_common (empty claim stack) and the process GATE_CONFIG put back afterwards."""
    for name in ("gate_common", "gate_dispatch", "gate_activities", "gate_ledger"):
        monkeypatch.delitem(sys.modules, name, raising=False)
    saved = os.environ.get("GATE_CONFIG")
    os.environ.pop("GATE_CONFIG", None)
    setup_env(tmp_path, monkeypatch, {KEY: KEYVAL})
    yield
    if saved is None:
        os.environ.pop("GATE_CONFIG", None)
    else:
        os.environ["GATE_CONFIG"] = saved


def _provider(name: str, literal: str) -> str:
    return (f'\n[providers.{name}]\ndriver = "claude"\nbase_url = "http://127.0.0.1:1"\nmodel = "m"\n'
            f'api_key = "{literal}"\n')


def _gate(tmp_path, monkeypatch, sub: str, literal: str):
    """A live real-dispatch Gate whose own config declares one literal key."""
    cfg = tmp_path / f"{sub}.toml"
    cfg.write_text(config_text([KEY]) + _provider(f"lit{sub}", literal))
    monkeypatch.setenv("SUBAGENT_CONFIG", str(cfg))
    holder = pytest.MonkeyPatch()
    try:
        _mod, gate = make_gate(tmp_path / sub, holder, "real", Shim(), f"r4{sub}")
    finally:
        holder.undo()
    return gate


def _common():
    if "gate_common" not in sys.modules:  # no Gate built yet: load the module the way the scripts do
        sys.modules["gate_common"] = load_script(SCRIPTS / "gate_common.py", "gate_common")
    return sys.modules["gate_common"]


def _audit_record(tmp_path: Path, **fields) -> str:
    log = tmp_path / "r4-audit.jsonl"
    log.unlink(missing_ok=True)
    os.environ["GATE_AUDIT_LOG"] = str(log)
    _common().audit("note", **fields)
    return log.read_text()


# ---- (1) B1: two live Gates, the older one's key is still redacted -------------------------------------------------


def test_the_older_live_gates_literal_is_redacted(tmp_path, monkeypatch):
    gate_a = _gate(tmp_path, monkeypatch, "a", LIT_A)
    _gate_b = _gate(tmp_path, monkeypatch, "b", LIT_B)
    # TCR-N3f-3: was "GATE_CONFIG is the newest Gate's"; D-r5: a Gate never sets the parent's variable.
    assert "GATE_CONFIG" not in os.environ, "a Gate set the parent's GATE_CONFIG"
    text = _audit_record(tmp_path, detail=f"A said {LIT_A}, B said {LIT_B}")
    assert LIT_B not in text, "the newest Gate's own literal was not redacted"
    assert LIT_A not in text, "the older live Gate's literal was not redacted (only the newest claim is read)"
    assert gate_a.run_dir.exists()


# ---- (2) B2: a value set externally between two claims survives both releases ---------------------------------------


def _hand_config(tmp_path: Path, name: str, env_name: str) -> str:
    path = tmp_path / f"{name}-config.json"
    path.write_text(json.dumps({"dispatch": "real", "key_names": [env_name], "config_paths": [],
                                "config_sha256": {}}))
    return str(path)


def test_a_value_set_between_two_claims_is_not_lost_when_they_are_released(tmp_path, monkeypatch):
    # TCR-N3f-3: the claim stack (claim_gate_config/release_gate_config) is removed by D-r5. The same situation, an
    # outer harness setting its own config while Gates come and go, is built with real Gates, and the weak
    # "redacted or still in GATE_CONFIG" is now both: X is redacted AND the variable still holds X, after each step.
    monkeypatch.setenv("N3F4_ENV_X", VAL_X)
    path_x = _hand_config(tmp_path, "x", "N3F4_ENV_X")
    gate_a = _gate(tmp_path, monkeypatch, "a", LIT_A)
    os.environ["GATE_CONFIG"] = path_x  # an outer harness sets its own config while Gate A is live
    gate_b = _gate(tmp_path, monkeypatch, "b", LIT_B)
    for step, victim in (("B released", "b"), ("A released", "a")):
        if victim == "b":
            del gate_b
        else:
            del gate_a
        for _ in range(3):
            gc.collect()
        assert VAL_X not in _audit_record(tmp_path, detail=f"x {VAL_X}"), f"after {step}, X is not redacted"
        assert os.environ.get("GATE_CONFIG") == path_x, f"after {step}, GATE_CONFIG no longer holds X"


# ---- (3) a vanished GATE_CONFIG with two live Gates redacts both -----------------------------------------------------


def test_with_two_live_gates_and_no_variable_both_keys_are_redacted(tmp_path, monkeypatch):
    _gate_a = _gate(tmp_path, monkeypatch, "a", LIT_A)
    _gate_b = _gate(tmp_path, monkeypatch, "b", LIT_B)
    os.environ.pop("GATE_CONFIG", None)  # TCR-N3f-4: already absent under D-r5; whatever removed it
    text = _audit_record(tmp_path, detail=f"{LIT_A} and {LIT_B}")
    assert LIT_A not in text and LIT_B not in text, "a live Gate's key was written after GATE_CONFIG vanished"


# ---- (4) an unreadable config in the union fails closed --------------------------------------------------------------


def test_an_unreadable_config_among_the_live_claims_writes_nothing(tmp_path, monkeypatch):
    # TCR-N3f-3: was "a live Gate's deleted config.json makes audit() raise". D-r5 reads a Gate's config once at
    # registration, so that is no longer asserted (n3f_r5 pins the opposite: it does not raise). The meaning that
    # stays, fail closed on an unreadable config, moves to the CURRENT GATE_CONFIG: deleted, audit() raises and
    # writes nothing.
    _gate_a = _gate(tmp_path, monkeypatch, "a", LIT_A)
    _gate_b = _gate(tmp_path, monkeypatch, "b", LIT_B)
    current = Path(_hand_config(tmp_path, "cur", "N3F4_ENV_X"))
    os.environ["GATE_CONFIG"] = str(current)
    current.unlink()  # the config the process currently points at can no longer be read
    log = tmp_path / "r4-audit.jsonl"
    log.unlink(missing_ok=True)
    os.environ["GATE_AUDIT_LOG"] = str(log)
    with pytest.raises(Exception):  # noqa: B017,PT011 - any refusal; the type is the builder's choice
        _common().audit("note", detail="nothing secret")
    assert not log.exists() or log.read_text() == "", "audit() wrote although a live config could not be read"
