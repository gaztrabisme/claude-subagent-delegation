"""N3: closing the N2 review's non-blocking gaps in the scale gate (real mode, fake sentinels)."""

from __future__ import annotations

import contextlib
import os
import signal
import stat
import subprocess
import sys
import time

import pytest

from ..n1b._util import ORCH, REPO
from ._common import (
    Shim,
    all_bytes,
    make_gate,
    settle,
    setup_env,
    worker_env,
)

KA, KB = "GATE_N3_KEY_A", "GATE_N3_KEY_B"
VA, VB = "n3-sentinel-A-51c0de77", "n3-sentinel-B-9a8b7c66"
SHORT = "n3-pfx-5c1e90"
LONG = SHORT + "-tailtail-2f4d11aa"


def _patch_run(mod, monkeypatch):
    monkeypatch.setattr(mod, "wait_for", lambda *a, **k: None)
    monkeypatch.setattr(mod, "stop", lambda *a, **k: None)
    monkeypatch.setattr(mod, "_killpg", lambda *a, **k: None)
    monkeypatch.setattr(mod, "alive", lambda pid: False)


def _no_value_on_disk(root, values):
    for path, data in all_bytes(root):
        for v in values:
            assert v.encode() not in data, f"a key value is on disk in {path.name}"


# 1. worker.log is redacted on disk -----------------------------------------------------------
def test_worker_log_has_no_key_value(tmp_path, monkeypatch):
    setup_env(tmp_path, monkeypatch, {KA: VA, KB: VB})
    shim = Shim(echo_names=[KA, KB])
    try:
        mod, gate = make_gate(tmp_path, monkeypatch, "real", shim, "t1")
        gate.spawn("worker", "gate_worker.py")
        for p in shim.real:
            p.wait(20)
        assert settle(gate), "the worker's output never reached worker.log"
        assert "ERROR provider rejected" in (gate.run_dir / "worker.log").read_text()
        _no_value_on_disk(tmp_path / "runs", [VA, VB])
    finally:
        shim.reap()


# 2. longest value is redacted first ------------------------------------------------------------
def test_prefix_values_fully_redacted_in_audit_and_log(tmp_path, monkeypatch):
    setup_env(tmp_path, monkeypatch, {KA: SHORT, KB: LONG})  # KA sorts first: shorter replaced first
    shim = Shim(echo_names=[KA, KB])
    try:
        mod, gate = make_gate(tmp_path, monkeypatch, "real", shim, "t2")
        gate.spawn("worker", "gate_worker.py")
        for p in shim.real:
            p.wait(20)
        assert settle(gate)
        gate.ingest_errors()
        assert "runtime_error" in gate.audit_log.read_text()
        for path, data in all_bytes(tmp_path / "runs"):
            assert b"tailtail" not in data, f"the tail of the longer value survived in {path.name}"
            assert SHORT.encode() not in data, f"a key value survived in {path.name}"
    finally:
        shim.reap()


def test_ingest_redacts_longer_value_first(tmp_path, monkeypatch):
    setup_env(tmp_path, monkeypatch, {KA: SHORT, KB: LONG})
    mod, gate = make_gate(tmp_path, monkeypatch, "real", Shim(), "t2b")
    (gate.run_dir / "worker.log").write_text(f"ERROR rejected {LONG} and {SHORT}\n")
    gate.ingest_errors()
    text = gate.audit_log.read_text()
    assert "tailtail" not in text and SHORT not in text


# 3. a key name may not collide with the gate's own variables --------------------------------------
@pytest.mark.parametrize("name", ["PATH", "HOME", "GATE_CONFIG", "GATE_AUDIT_LOG",
                                  "PYTHONUNBUFFERED"])
def test_key_name_colliding_with_gate_variable(tmp_path, monkeypatch, capsys, name):
    value = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"),
             "HOME": str(tmp_path / "home")}.get(name, "n3-collide-sentinel-77aa")
    setup_env(tmp_path, monkeypatch, {name: value}, name=f"c_{name}.toml")
    parent_value = os.environ[name]
    shim = Shim()
    try:
        mod, gate = make_gate(tmp_path, monkeypatch, "real", shim, f"t3_{name}")
    except (Exception, SystemExit):  # refused: nothing started yet
        assert not shim.calls
        return
    out = capsys.readouterr()
    gate.spawn("worker", "gate_worker.py")
    env = worker_env(shim)
    assert env[name] == gate.env[name], "the gate's own value was overwritten"
    assert parent_value not in gate.secrets, "the colliding variable is treated as a secret"
    assert name in out.out + out.err, "the skip is not reported"


# 4. real-mode output scan --------------------------------------------------------------------
def test_real_run_writes_no_key_value_anywhere(tmp_path, monkeypatch, capsys):
    setup_env(tmp_path, monkeypatch, {KA: VA, KB: VB})
    shim = Shim(echo_names=[KA, KB])
    try:
        mod, gate = make_gate(tmp_path, monkeypatch, "real", shim, "t4")
        _patch_run(mod, monkeypatch)
        # The bar is lifted only to exercise the post-bar paths; tests/graph_gate/n3port pins the default.
        monkeypatch.setattr(mod, "real_barred", lambda cfg: False)
        gate.run()
        for p in shim.real:
            p.wait(20)
        settle(gate)
        gate.ingest_errors()
        out = capsys.readouterr()
        for v in (VA, VB):
            assert v not in out.out and v not in out.err
            for argv, _ in shim.calls:
                assert not any(v in a for a in argv)
        _no_value_on_disk(tmp_path / "runs", [VA, VB])
        assert any(p.name == "audit.jsonl" for p, _ in all_bytes(tmp_path / "runs"))
    finally:
        shim.reap()


# 7. SIGHUP is handled like SIGTERM ----------------------------------------------------------------
def _alive(pid):
    try:
        os.kill(pid, 0)
    except OSError:
        return False
    out = subprocess.run(["ps", "-o", "stat=", "-p", str(pid)], capture_output=True,
                         text=True).stdout.strip()
    return bool(out) and not out.startswith("Z")


def test_sighup_leaves_no_child(tmp_path):
    pytest.importorskip("temporalio")
    pidfile = tmp_path / "server.pid"
    fake = tmp_path / "fake-temporal"
    fake.write_text(f"#!/bin/sh\necho $$ > {pidfile}\nexec sleep 300\n")
    fake.chmod(fake.stat().st_mode | stat.S_IXUSR)
    env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "HOME": str(tmp_path),
           "TEMPORAL_BIN": str(fake)}
    orch = subprocess.Popen(
        [sys.executable, str(ORCH), "--dispatch", "fake", "--run-root", str(tmp_path / "runs"),
         "--timeout", "60"], cwd=REPO, env=env, stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL, start_new_session=True,
        preexec_fn=lambda: signal.signal(signal.SIGHUP, signal.SIG_DFL))
    child = None
    try:
        end = time.monotonic() + 40
        while time.monotonic() < end and not (pidfile.exists() and pidfile.read_text().strip()):
            time.sleep(0.2)
        assert pidfile.exists(), "the fake server never started"
        child = int(pidfile.read_text().strip())
        os.kill(orch.pid, signal.SIGHUP)
        with contextlib.suppress(subprocess.TimeoutExpired):
            orch.wait(120)
        end = time.monotonic() + 15
        while time.monotonic() < end and _alive(child):
            time.sleep(0.3)
        assert not _alive(child), "SIGHUP left the server child running"
    finally:
        with contextlib.suppress(OSError):
            os.killpg(orch.pid, signal.SIGKILL)
        if child:
            with contextlib.suppress(OSError):
                os.kill(child, signal.SIGKILL)
        with contextlib.suppress(Exception):
            orch.wait(5)


# 8. REPO/.subagent/config.toml does not add key names -----------------------------------------------
def test_repo_local_config_key_name_not_passed(tmp_path, monkeypatch, capsys):
    from subagent import config  # noqa: F401  (import before REPO is patched)

    KR, VR = "GATE_N3_REPO_ONLY", "n3-sentinel-R-33d2e1f0"
    setup_env(tmp_path, monkeypatch, {KA: VA})
    fake_repo = tmp_path / "repo"
    (fake_repo / ".subagent").mkdir(parents=True)
    (fake_repo / ".subagent" / "config.toml").write_text(
        '[providers.prepo]\ndriver = "claude"\nbase_url = "http://127.0.0.1:1"\n'
        f'model = "m"\napi_key_env = "{KR}"\n')
    monkeypatch.setenv(KR, VR)
    shim = Shim()
    from ..n1b._util import load
    mod = load(ORCH, "orchestrate_n3_t8")
    monkeypatch.setattr(mod, "REPO", fake_repo)
    mod2, gate = make_gate(tmp_path, monkeypatch, "real", shim, "t8", mod=mod)
    gate.spawn("worker", "gate_worker.py")
    env = worker_env(shim)
    assert env[KA] == VA, "the declared key must still pass (control)"
    assert KR not in env and VR not in env.values()
    assert VR not in gate.secrets
    out = capsys.readouterr()
    assert VR not in out.out + out.err
