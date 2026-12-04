"""N3f round 3: the GATE_CONFIG lifetime and the empty-config_paths digest rule (spec: SPEC.md)."""
from __future__ import annotations

import contextlib
import gc
import os
import sys
from pathlib import Path

import pytest

from ..n1b._util import ORCH
from ..n1b._util import load as load_script
from ..n3._common import Shim, make_gate, setup_env

SCRIPTS = ORCH.parent
KEY = "N3F3_KEY"
KEYVAL = "n3f3-key-value-6a7b8c9d0e1f"
OUTER = "/nonexistent/outer-harness/config.json"


def _gate(tmp_path, monkeypatch, tag, sub=None):
    """A real-dispatch Gate whose references are released (nothing keeps it alive but the caller)."""
    holder = pytest.MonkeyPatch()  # make_gate patches the gate; undoing it frees the gate for collection
    try:
        mod, gate = make_gate(tmp_path / sub if sub else tmp_path, holder, "real", Shim(), tag)
    except BaseException:
        holder.undo()
        raise
    holder.undo()
    return mod, gate


@pytest.fixture
def env(tmp_path, monkeypatch):
    setup_env(tmp_path, monkeypatch, {KEY: KEYVAL})
    saved = os.environ.get("GATE_CONFIG")
    yield
    if saved is None:
        os.environ.pop("GATE_CONFIG", None)
    else:
        os.environ["GATE_CONFIG"] = saved


def _collect():
    for _ in range(3):
        gc.collect()


# ---- 1. collecting a Gate leaves the process with the GATE_CONFIG others rely on (DeepSeek r2 B1) -------------


def test_a_value_set_before_the_gate_is_restored_when_it_is_collected(tmp_path, env):
    os.environ["GATE_CONFIG"] = OUTER
    mod, gate = _gate(tmp_path, None, "r1")
    # TCR-N3f-3: was "a live Gate owns GATE_CONFIG" and "collecting restores it". D-r5: a Gate never touches the
    # parent's variable, so it is unchanged while the Gate lives and after it is collected; the children's value
    # comes through Gate.env. (Redaction while the Gate lives and after collection is pinned in n3f_r5.)
    assert os.environ["GATE_CONFIG"] == OUTER, "a live Gate changed the parent's GATE_CONFIG"
    assert gate.env["GATE_CONFIG"] == str(gate.run_dir / "config.json"), "the children lost their GATE_CONFIG"
    del gate, mod
    _collect()
    assert os.environ.get("GATE_CONFIG") == OUTER, \
        "collecting the Gate changed the GATE_CONFIG that was set before it"


def test_collecting_one_gate_keeps_the_config_of_another_live_gate(tmp_path, env, monkeypatch):
    # TCR-N3f-3: was "GATE_CONFIG follows the newest live Gate, survives B's collection, is gone after A's". D-r5:
    # no Gate sets the variable, so it stays absent throughout, and the property that mattered (live Gate A's key
    # is still redacted after Gate B is collected) is asserted on the audit record instead of on the variable.
    os.environ.pop("GATE_CONFIG", None)
    mod_a, gate_a = _gate(tmp_path, None, "r2a", sub="a")
    mod_b, gate_b = _gate(tmp_path, None, "r2b", sub="b")
    assert "GATE_CONFIG" not in os.environ, "a Gate set the parent's GATE_CONFIG"
    del gate_b, mod_b
    _collect()
    assert "GATE_CONFIG" not in os.environ, "collecting Gate B set the parent's GATE_CONFIG"
    # TCR-N3f-4: Gate.__init__ repoints the parent's GATE_AUDIT_LOG at its own file, so a log set before the Gates are
    # built is never written. Point it at live Gate A's own audit log (set after the build) and read that.
    log = gate_a.audit_log
    monkeypatch.setenv("GATE_AUDIT_LOG", str(log))
    mod_a.audit("note", detail=f"provider said {KEYVAL}")
    written = log.read_text()
    assert "provider said" in written, "the audit record was not written"
    assert KEYVAL not in written, "collecting Gate B stopped live Gate A's key from being redacted"
    del gate_a
    _collect()
    assert "GATE_CONFIG" not in os.environ, "the last Gate to go left a value that nothing owns"


# ---- 2. audit() never writes unredacted because GATE_CONFIG vanished (DeepSeek r2 B1) ---------------------------


def test_audit_with_a_live_gate_never_writes_the_key_when_the_variable_vanishes(tmp_path, env):
    os.environ.pop("GATE_CONFIG", None)
    mod, gate = _gate(tmp_path, None, "a1")
    audit_log = gate.audit_log
    os.environ.pop("GATE_CONFIG", None)  # TCR-N3f-4: a Gate never sets it under D-r5, so it is already absent; whatever removed it (an outer harness, another thread)
    with contextlib.suppress(Exception):  # refusing to write is correct; the type is the builder's choice
        mod.audit("note", detail=f"provider said {KEYVAL}")
    written = audit_log.read_bytes() if audit_log.exists() else b""
    assert KEYVAL.encode() not in written, "audit() wrote the key value unredacted after GATE_CONFIG vanished"
    assert gate.run_dir.exists()


# ---- 3. empty config_paths (DeepSeek r2 non-blocking 1) -----------------------------------------------------------


def _stub_registry(monkeypatch):
    from subagent import runs
    from subagent.guard import supervisor

    class Reg:
        def __init__(self, settings):
            self.settings = settings
            self.trace = None

        def shutdown(self):
            pass

    class Sup:
        def __init__(self, *a, **k):
            pass

        def cleanup(self):
            pass

    monkeypatch.setattr(runs, "Registry", Reg)
    monkeypatch.setattr(supervisor, "Supervisor", Sup)


def _dispatcher_module(monkeypatch, tag):
    for name in ("gate_common", "gate_dispatch", "gate_activities", "gate_ledger"):
        monkeypatch.delitem(sys.modules, name, raising=False)
    return load_script(SCRIPTS / "gate_dispatch.py", f"gate_dispatch_n3f3_{tag}")


def _cfg(tmp_path: Path, **over) -> dict:
    cfg = {"run_dir": str(tmp_path / "run"), "config_paths": [], "trace_path": str(tmp_path / "t.jsonl")}
    cfg.update(over)
    return cfg


def test_an_empty_path_list_with_an_explicit_empty_digest_map_is_accepted(tmp_path, monkeypatch):
    _stub_registry(monkeypatch)
    mod = _dispatcher_module(monkeypatch, "e1")
    mod.RealDispatcher(_cfg(tmp_path, config_sha256={}))


@pytest.mark.parametrize("digests", [None, [], "x", {"/some/unlisted/file.toml": "absent"}],
                         ids=["null", "list", "string", "digest_for_an_unlisted_path"])
def test_an_empty_path_list_never_accepts_a_malformed_or_extra_digest_field(tmp_path, monkeypatch, digests):
    _stub_registry(monkeypatch)
    mod = _dispatcher_module(monkeypatch, "e2")
    with pytest.raises(Exception):  # noqa: B017,PT011 - any refusal
        mod.RealDispatcher(_cfg(tmp_path, config_sha256=digests))

