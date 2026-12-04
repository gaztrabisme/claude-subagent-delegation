"""N3f round 5: an append-only redaction registry (design D-r5; spec: SPEC.md).

Real mode stays barred; real-dispatch Gates are only constructed. The tests observe behaviour, not the registry's names."""
from __future__ import annotations

import ast
import gc
import json
import os
import sys
import threading
from pathlib import Path

import pytest

from ..n1b._util import ORCH, REPO
from ..n1b._util import load as load_script
from ..n3._common import Shim, config_text, make_gate, setup_env

SCRIPTS = ORCH.parent
KEY = "N3F5_KEY"
KEYVAL = "n3f5-key-value-2d3e4f5a6b7c"
LIT_A, LIT_B, LIT_S = "n3f5-literal-A-1a2b3c4d5e", "n3f5-literal-B-6f7a8b9c0d", "n3f5-literal-S-7e8f9a0b1c"
VAL_X = "n3f5-env-X-5a6b7c8d9e"
OUTER = "/nonexistent/outer-harness/config.json"


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    """A fresh gate_common (empty registry), and the process GATE_CONFIG put back afterwards."""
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


def _gate(tmp_path, monkeypatch, sub: str, literal: str, cfg_file: Path | None = None):
    """A real-dispatch Gate whose own config declares one literal key; nothing but the caller keeps it alive."""
    if cfg_file is None:
        cfg_file = tmp_path / f"{sub}.toml"
        cfg_file.write_text(config_text([KEY]) + _provider(f"lit{sub}", literal))
    monkeypatch.setenv("SUBAGENT_CONFIG", str(cfg_file))
    holder = pytest.MonkeyPatch()
    try:
        _mod, gate = make_gate(tmp_path / sub, holder, "real", Shim(), f"r5{sub}")
    finally:
        holder.undo()
    return gate


def _common():
    if "gate_common" not in sys.modules:
        sys.modules["gate_common"] = load_script(SCRIPTS / "gate_common.py", "gate_common")
    return sys.modules["gate_common"]


def _audit(tmp_path: Path, **fields) -> str:
    log = tmp_path / "r5-audit.jsonl"
    log.unlink(missing_ok=True)
    os.environ["GATE_AUDIT_LOG"] = str(log)
    _common().audit("note", **fields)
    return log.read_text()


def _collect():
    for _ in range(3):
        gc.collect()


def _hand_config(tmp_path: Path, name: str, env_name: str) -> str:
    path = tmp_path / f"{name}-config.json"
    path.write_text(json.dumps({"dispatch": "real", "key_names": [env_name], "config_paths": [],
                                "config_sha256": {}}))
    return str(path)


# ---- (a) a released or collected Gate's secrets stay redacted ----------------------------------------------------


def test_a_collected_gates_literal_and_key_name_value_are_still_redacted(tmp_path, monkeypatch):
    gate = _gate(tmp_path, monkeypatch, "a", LIT_A)
    del gate
    _collect()
    text = _audit(tmp_path, detail=f"literal {LIT_A}, key {KEYVAL}")
    assert LIT_A not in text, "a collected Gate's literal key is written unredacted"
    assert KEYVAL not in text, "a collected Gate's key-name value is written unredacted"


def test_two_gates_with_the_same_config_file_never_lose_redaction(tmp_path, monkeypatch):
    shared = tmp_path / "shared.toml"
    shared.write_text(config_text([KEY]) + _provider("shared", LIT_S))
    gate_1 = _gate(tmp_path, monkeypatch, "a", LIT_S, cfg_file=shared)
    gate_2 = _gate(tmp_path, monkeypatch, "b", LIT_S, cfg_file=shared)
    del gate_1
    _collect()
    assert LIT_S not in _audit(tmp_path, detail=f"x {LIT_S}"), "redaction lost after the first of two Gates went"
    del gate_2
    _collect()
    assert LIT_S not in _audit(tmp_path, detail=f"x {LIT_S}"), "redaction lost after the last Gate went"


def test_a_gate_whose_config_path_equals_an_externally_set_value_never_loses_redaction(tmp_path, monkeypatch):
    gate_a = _gate(tmp_path, monkeypatch, "a", LIT_A)
    external = str(gate_a.run_dir / "config.json")
    os.environ["GATE_CONFIG"] = external  # an outer harness points at A's own config
    gate_b = _gate(tmp_path, monkeypatch, "b", LIT_B)
    del gate_a, gate_b
    _collect()
    text = _audit(tmp_path, detail=f"{LIT_A} {LIT_B}")
    assert LIT_A not in text and LIT_B not in text, "a literal was written after the Gates were collected"
    assert os.environ.get("GATE_CONFIG") == external, "the harness's own value was changed"


# ---- (b)/(c) deleted configs: a released Gate's is ignored, the current one is required ---------------------------


def test_a_deleted_config_of_a_released_gate_does_not_stop_audit(tmp_path, monkeypatch):
    gate = _gate(tmp_path, monkeypatch, "a", LIT_A)
    cfg_json = gate.run_dir / "config.json"
    del gate
    _collect()
    cfg_json.unlink()
    text = _audit(tmp_path, detail=f"x {LIT_A}")  # must not raise: that config was read once, at registration
    assert LIT_A not in text, "the released Gate's literal was not kept after its config.json vanished"


def test_a_deleted_current_gate_config_stops_audit(tmp_path):
    path = _hand_config(tmp_path, "cur", "N3F5_CUR")
    os.environ["N3F5_CUR"] = "n3f5-current-value-0a1b2c"
    os.environ["GATE_CONFIG"] = path
    Path(path).unlink()
    log = tmp_path / "w.jsonl"
    os.environ["GATE_AUDIT_LOG"] = str(log)
    with pytest.raises(Exception):  # noqa: B017,PT011
        _common().audit("note", detail="nothing")
    assert not log.exists() or log.read_text() == ""


@pytest.mark.parametrize("content", ["not json {", ""])
def test_an_unreadable_current_gate_config_stops_audit(tmp_path, content):
    path = tmp_path / "bad-config.json"
    path.write_text(content)
    os.environ["GATE_CONFIG"] = str(path)
    log = tmp_path / "w2.jsonl"
    os.environ["GATE_AUDIT_LOG"] = str(log)
    with pytest.raises(Exception):  # noqa: B017,PT011
        _common().audit("note", detail="nothing")
    assert not log.exists() or log.read_text() == ""


# ---- (d) secret_values snapshots the registry under the lock -----------------------------------------------------


def _lock_names(tree: ast.Module) -> set[str]:
    names = set()
    for node in tree.body:
        if isinstance(node, ast.Assign) and isinstance(node.value, ast.Call):
            f = node.value.func
            if isinstance(f, ast.Attribute) and f.attr in ("Lock", "RLock"):
                names |= {t.id for t in node.targets if isinstance(t, ast.Name)}
        if isinstance(node, ast.AnnAssign) and isinstance(node.value, ast.Call):
            f = node.value.func
            if isinstance(f, ast.Attribute) and f.attr in ("Lock", "RLock") and isinstance(node.target, ast.Name):
                names.add(node.target.id)
    return names


def test_secret_values_takes_a_snapshot_under_a_lock():
    """Structural: a `with <module lock>:` is reachable from secret_values (directly or through module functions)."""
    tree = ast.parse((SCRIPTS / "gate_common.py").read_text(encoding="utf-8"))
    locks = _lock_names(tree)
    assert locks, "gate_common holds no lock"
    funcs = {n.name: n for n in tree.body if isinstance(n, ast.FunctionDef)}
    seen, todo = set(), ["secret_values"]
    while todo:
        name = todo.pop()
        if name in seen or name not in funcs:
            continue
        seen.add(name)
        for node in ast.walk(funcs[name]):
            if isinstance(node, ast.With):
                for item in node.items:
                    ctx = item.context_expr
                    if isinstance(ctx, ast.Name) and ctx.id in locks:
                        return
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
                todo.append(node.func.id)
    pytest.fail(f"secret_values (and {sorted(seen - {'secret_values'})}) never takes a module lock")


def test_a_registered_secret_is_never_skipped_while_gates_come_and_go(tmp_path, monkeypatch):
    """Stress (may pass today too; the structural test above is the one that fails): A is registered first, then Gates
    are built and collected while another thread keeps redacting A's literal."""
    gate_a = _gate(tmp_path, monkeypatch, "a", LIT_A)
    common = _common()
    misses: list[str] = []
    stop = threading.Event()

    def watcher():
        while not stop.is_set():
            out = common.redact_obj(f"x {LIT_A} y")
            if LIT_A in out:
                misses.append(out)
                return

    thread = threading.Thread(target=watcher)
    thread.start()
    try:
        for i in range(8):
            _gate(tmp_path, monkeypatch, f"s{i}", f"n3f5-stress-literal-{i:04d}-xyz")
            _collect()
    finally:
        stop.set()
        thread.join(30)
    assert misses == [], "a registered literal was skipped while Gates were created and collected"
    assert gate_a.run_dir.exists()


# ---- (e) the parent's GATE_CONFIG is never written or restored by a Gate -----------------------------------------


def test_gate_setup_and_teardown_leave_an_existing_gate_config_alone(tmp_path, monkeypatch):
    os.environ["GATE_CONFIG"] = OUTER
    gate = _gate(tmp_path, monkeypatch, "a", LIT_A)
    assert os.environ["GATE_CONFIG"] == OUTER, "Gate setup changed the parent's GATE_CONFIG"
    del gate
    _collect()
    assert os.environ["GATE_CONFIG"] == OUTER, "Gate teardown changed the parent's GATE_CONFIG"


def test_gate_setup_and_teardown_do_not_create_gate_config(tmp_path, monkeypatch):
    gate = _gate(tmp_path, monkeypatch, "a", LIT_A)
    assert "GATE_CONFIG" not in os.environ, "Gate setup set GATE_CONFIG in the parent"
    own = str(gate.run_dir / "config.json")
    assert gate.env["GATE_CONFIG"] == own and gate.worker_env["GATE_CONFIG"] == own, \
        "the children no longer get GATE_CONFIG through Gate.env"
    del gate
    _collect()
    assert "GATE_CONFIG" not in os.environ


def test_the_gate_scripts_do_not_assign_the_parents_variable():
    """No script writes os.environ['GATE_CONFIG'] any more (children get it through Gate.env)."""
    for name in ("orchestrate.py", "gate_common.py"):
        tree = ast.parse((REPO / "scripts" / "graph_scale_gate" / name).read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Assign):
                for t in node.targets:
                    if (isinstance(t, ast.Subscript) and isinstance(t.value, ast.Attribute)
                            and t.value.attr == "environ" and isinstance(t.slice, ast.Constant)
                            and t.slice.value == "GATE_CONFIG"):
                        pytest.fail(f"{name}:{node.lineno} assigns os.environ['GATE_CONFIG']")


# ---- (f) the r3 and r4 redaction cases still hold -----------------------------------------------------------------


def test_the_older_live_gates_literal_is_redacted_beside_a_newer_one(tmp_path, monkeypatch):
    gate_a = _gate(tmp_path, monkeypatch, "a", LIT_A)
    gate_b = _gate(tmp_path, monkeypatch, "b", LIT_B)
    text = _audit(tmp_path, detail=f"A {LIT_A} B {LIT_B}")
    assert LIT_A not in text and LIT_B not in text
    assert gate_a.run_dir.exists() and gate_b.run_dir.exists()


def test_with_two_live_gates_and_no_variable_both_keys_are_redacted(tmp_path, monkeypatch):
    _a = _gate(tmp_path, monkeypatch, "a", LIT_A)
    _b = _gate(tmp_path, monkeypatch, "b", LIT_B)
    os.environ.pop("GATE_CONFIG", None)
    text = _audit(tmp_path, detail=f"{LIT_A} and {LIT_B}")
    assert LIT_A not in text and LIT_B not in text


def test_a_config_set_externally_between_two_gates_stays_redacted_while_it_is_set(tmp_path, monkeypatch):
    monkeypatch.setenv("N3F5_ENV_X", VAL_X)
    external = _hand_config(tmp_path, "x", "N3F5_ENV_X")
    gate_a = _gate(tmp_path, monkeypatch, "a", LIT_A)
    os.environ["GATE_CONFIG"] = external
    gate_b = _gate(tmp_path, monkeypatch, "b", LIT_B)
    del gate_a, gate_b
    _collect()
    text = _audit(tmp_path, detail=f"x {VAL_X} {LIT_A} {LIT_B}")
    assert VAL_X not in text and LIT_A not in text and LIT_B not in text
    assert os.environ.get("GATE_CONFIG") == external
