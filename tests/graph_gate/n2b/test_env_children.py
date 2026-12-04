"""N2 fix round: every child the gate starts (run and Popen) gets an explicit, key-free env.

Same temp config and fake sentinels as tests/graph_gate/n2. Nothing real starts.
"""

from __future__ import annotations

import json
import subprocess
import types
from argparse import Namespace
from pathlib import Path

import pytest

from ..n1b._util import ORCH, load
from ..n2.test_real_env import (
    CONFIG_TEXT,
    KEY_A,
    KEY_B,
    OTHER,
    SENTINELS,
    VAL_A,
    VAL_B,
    VAL_O,
)

INHERITED = "<inherited>"


@pytest.fixture
def parent_env(tmp_path, monkeypatch):
    home = tmp_path / "home"
    home.mkdir()
    cfg = tmp_path / "gate-test-config.toml"
    cfg.write_text(CONFIG_TEXT)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("SUBAGENT_CONFIG", str(cfg))
    monkeypatch.setenv(KEY_A, VAL_A)
    monkeypatch.setenv(KEY_B, VAL_B)
    monkeypatch.setenv(OTHER, VAL_O)
    monkeypatch.setenv("GATE_AUDIT_LOG", "restore-me")
    return cfg


class Rec:
    def __init__(self):
        self.calls: list[tuple[list[str], object]] = []

    @staticmethod
    def _env(kw):
        env = kw.get("env")
        return INHERITED if env is None else dict(env)

    def popen(self, argv, *a, **kw):
        self.calls.append(([str(x) for x in argv], self._env(kw)))
        return types.SimpleNamespace(pid=987654, returncode=None, poll=lambda: None,
                                     wait=lambda *a, **k: 0, kill=lambda: None)

    def run(self, argv, *a, **kw):
        self.calls.append(([str(x) for x in argv], self._env(kw)))
        return types.SimpleNamespace(returncode=0, stdout="", stderr="")


def _gate(tmp_path, monkeypatch, dispatch, rec=None, run=None):
    mod = load(ORCH, f"orchestrate_n2b_{dispatch}")
    rec = rec or Rec()
    shim = types.SimpleNamespace(**{k: getattr(subprocess, k) for k in dir(subprocess)
                                    if not k.startswith("__")})
    shim.Popen = rec.popen
    shim.run = run or rec.run
    monkeypatch.setattr(mod, "subprocess", shim)
    args = Namespace(run_root=str(tmp_path / "runs"), dispatch=dispatch, port=45997,
                     omlx_estimate=0.0, deepseek_estimate=0.05, budget_cap=0.3,
                     deepseek_total=20, trace=None, timeout=5.0)
    gate = mod.Gate(args)

    async def no_health(*a, **k):
        return None
    monkeypatch.setattr(gate, "_health", no_health)
    return mod, gate, rec


def _clean(env, where):
    assert env != INHERITED, f"{where}: env not passed (child inherits the parent's)"
    assert KEY_A not in env and KEY_B not in env, where
    assert "SUBAGENT_CONFIG" not in env and OTHER not in env, where
    assert not any(v in SENTINELS for v in env.values()), where


@pytest.mark.parametrize("dispatch", ["fake", "real"])
def test_report_ps_and_signal_children_get_clean_env(tmp_path, monkeypatch, parent_env, dispatch):
    mod, gate, rec = _gate(tmp_path, monkeypatch, dispatch)
    # The bar is lifted only to exercise the post-bar paths; tests/graph_gate/n3port pins the default.
    monkeypatch.setattr(mod, "real_barred", lambda cfg: False)
    monkeypatch.setattr(mod, "wait_for", lambda *a, **k: None)
    monkeypatch.setattr(mod, "stop", lambda *a, **k: None)
    monkeypatch.setattr(mod, "_killpg", lambda *a, **k: None)
    monkeypatch.setattr(mod, "alive", lambda pid: False)
    gate.run()  # drives the owner-signal run, shutdown's ps runs and report()'s audit run
    kinds = {"ps": 0, "signal": 0, "audit": 0}
    for argv, env in rec.calls:
        if argv and argv[0] == "ps":
            kinds["ps"] += 1
            _clean(env, "ps")
        elif any(a.endswith("audit_gate.py") for a in argv):
            kinds["audit"] += 1
            _clean(env, "audit_gate")
        elif "signal" in argv and any(a.endswith("gate_client.py") for a in argv):
            kinds["signal"] += 1
            _clean(env, "signal")
    assert all(kinds.values()), kinds
    # direct calls too
    rec.calls.clear()
    gate.report(tmp_path / "trace.jsonl")
    mod.descendants(1)
    assert len(rec.calls) == 2
    for argv, env in rec.calls:
        _clean(env, argv[0])


def test_real_mode_output_has_names_not_values(tmp_path, monkeypatch, parent_env, capsys):
    _gate(tmp_path, monkeypatch, "real")
    out = capsys.readouterr().out
    assert KEY_A in out and KEY_B in out
    assert not any(s in out for s in SENTINELS)


def test_empty_key_in_parent_is_absent(tmp_path, monkeypatch, parent_env):
    monkeypatch.setenv(KEY_A, "")
    _, gate, rec = _gate(tmp_path, monkeypatch, "real")
    gate.spawn("worker", "gate_worker.py")
    env = next(e for argv, e in rec.calls if any(a.endswith("gate_worker.py") for a in argv))
    assert KEY_A not in env
    assert env[KEY_B] == VAL_B


def test_relative_config_path_is_made_absolute(tmp_path, monkeypatch, parent_env):
    monkeypatch.chdir(parent_env.parent)
    monkeypatch.setenv("SUBAGENT_CONFIG", parent_env.name)
    _, gate, rec = _gate(tmp_path, monkeypatch, "real")
    gate.spawn("worker", "gate_worker.py")
    env = next(e for argv, e in rec.calls if any(a.endswith("gate_worker.py") for a in argv))
    got = env["SUBAGENT_CONFIG"]
    assert Path(got).is_absolute(), got
    assert Path(got).resolve() == parent_env.resolve()
    assert env[KEY_A] == VAL_A  # the name lookup used the same file


def test_ingest_errors_redacts_passed_key_values(tmp_path, monkeypatch, parent_env):
    _, gate, _ = _gate(tmp_path, monkeypatch, "real")
    (gate.run_dir / "worker.log").write_text(
        f"ERROR provider rejected key {VAL_A} and header Bearer {VAL_B}\n"
        "ERROR plain failure without secrets\n", encoding="utf-8")
    gate.ingest_errors()
    text = gate.audit_log.read_text(encoding="utf-8")
    assert not any(s in text for s in SENTINELS)
    events = [json.loads(line) for line in text.splitlines() if line.strip()]
    assert sum(1 for e in events if e.get("type") == "runtime_error") == 2


def test_ps_timeout_does_not_abort_shutdown(tmp_path, monkeypatch, parent_env):
    rec = Rec()

    def run(argv, *a, **kw):
        if argv and argv[0] == "ps":
            raise subprocess.TimeoutExpired(argv, 30)
        return rec.run(argv, *a, **kw)

    mod, gate, _ = _gate(tmp_path, monkeypatch, "fake", rec=rec, run=run)
    stopped = []
    monkeypatch.setattr(mod, "stop", lambda proc, *a, **k: stopped.append(proc))
    monkeypatch.setattr(mod, "_killpg", lambda *a, **k: None)
    monkeypatch.setattr(mod, "alive", lambda pid: False)
    live = lambda: types.SimpleNamespace(pid=987655, poll=lambda: None,  # noqa: E731
                                         wait=lambda *a, **k: 0)
    gate.worker, gate.server, gate.clients = live(), live(), {"c": live()}
    worker, server = gate.worker, gate.server
    gate.shutdown()
    assert worker in stopped and server in stopped
