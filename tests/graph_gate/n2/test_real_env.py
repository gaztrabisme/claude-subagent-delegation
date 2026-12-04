"""N2: in `--dispatch real` only, the worker (and only the worker) gets the provider keys.

Driven through the existing seams `Gate.spawn` and `Gate.start_server` with a recording
`subprocess` shim, so no process starts. Only fake sentinel values are used.
"""

from __future__ import annotations

import contextlib
import os
import shutil
import signal
import subprocess
import sys
import threading
import time
import types
from argparse import Namespace

import pytest

from ..n1b._util import ORCH, REPO, load

KEY_A, KEY_B, OTHER = "GATE_TEST_KEY_A", "GATE_TEST_KEY_B", "GATE_TEST_OTHER"
VAL_A, VAL_B, VAL_O = "sentinel-A-7f3e91c2", "sentinel-B-4d1a88b0", "sentinel-O-92c0ffee"
SENTINELS = (VAL_A, VAL_B, VAL_O)
CONFIG_TEXT = f"""
[core]
default_provider = "omlx"

[providers.omlx]
driver = "claude"
base_url = "http://127.0.0.1:1"
model = "m"
api_key_env = "{KEY_A}"

[providers.deepseek]
driver = "claude"
base_url = "http://127.0.0.1:1"
model = "m"
api_key_env = "{KEY_B}"
"""


@pytest.fixture
def parent_env(tmp_path, monkeypatch):
    home = tmp_path / "home"
    home.mkdir()
    cfg = tmp_path / "gate-test-config.toml"
    cfg.write_text(CONFIG_TEXT)
    monkeypatch.setenv("HOME", str(home))  # no real user config is layered in
    monkeypatch.setenv("SUBAGENT_CONFIG", str(cfg))
    monkeypatch.setenv(KEY_A, VAL_A)
    monkeypatch.setenv(KEY_B, VAL_B)
    monkeypatch.setenv(OTHER, VAL_O)
    monkeypatch.setenv("GATE_AUDIT_LOG", "restore-me")  # Gate() overwrites; monkeypatch restores
    return cfg


class Recorder:
    def __init__(self):
        self.calls: list[tuple[list[str], dict[str, str]]] = []

    def popen(self, argv, *a, **kw):
        self.calls.append(([str(x) for x in argv], dict(kw.get("env") or {})))
        return types.SimpleNamespace(pid=1, returncode=None, poll=lambda: None,
                                     wait=lambda *a, **k: 0, kill=lambda: None)


def _gate(tmp_path, monkeypatch, dispatch):
    mod = load(ORCH, f"orchestrate_n2_{dispatch}")
    rec = Recorder()
    shim = types.SimpleNamespace(**{k: getattr(subprocess, k) for k in dir(subprocess)
                                    if not k.startswith("__")})
    shim.Popen = rec.popen
    monkeypatch.setattr(mod, "subprocess", shim)
    args = Namespace(run_root=str(tmp_path / "runs"), dispatch=dispatch, port=45998,
                     omlx_estimate=0.0, deepseek_estimate=0.05, budget_cap=0.3)
    gate = mod.Gate(args)

    async def no_health(*a, **k):
        return None
    monkeypatch.setattr(gate, "_health", no_health)
    return mod, gate, rec


def _spawn_all(gate, rec):
    gate.start_server(restart=False)
    gate.spawn("worker", "gate_worker.py")
    gate.spawn("client-root-1", "gate_client.py", "submit", "--root-id", "root-1")
    gate.spawn("client-root-2", "gate_client.py", "submit", "--root-id", "root-2")
    gate.spawn("client-root-1-restarted", "gate_client.py", "submit", "--root-id", "root-1",
               "--restarted")
    gate.start_server(restart=True)
    server_envs = [e for argv, e in rec.calls if "server" in argv]
    worker = [e for argv, e in rec.calls if any(a.endswith("gate_worker.py") for a in argv)]
    clients = [e for argv, e in rec.calls if any(a.endswith("gate_client.py") for a in argv)]
    assert len(server_envs) == 2 and len(worker) == 1 and len(clients) == 3
    return server_envs, worker[0], clients


def _no_secrets(env):
    assert KEY_A not in env and KEY_B not in env and "SUBAGENT_CONFIG" not in env
    assert OTHER not in env
    assert not any(v in SENTINELS for v in env.values())


def test_real_worker_gets_keys_and_config_only(tmp_path, monkeypatch, parent_env):
    _, gate, rec = _gate(tmp_path, monkeypatch, "real")
    servers, worker, clients = _spawn_all(gate, rec)
    assert worker[KEY_A] == VAL_A and worker[KEY_B] == VAL_B
    assert worker["SUBAGENT_CONFIG"] == str(parent_env)
    assert OTHER not in worker and VAL_O not in worker.values()
    allowed = {"PATH", "HOME", "LANG", "TERM", "TMPDIR", "GATE_AUDIT_LOG", "GATE_CONFIG",
               "PYTHONUNBUFFERED", KEY_A, KEY_B, "SUBAGENT_CONFIG"}
    assert set(worker) <= allowed, sorted(set(worker) - allowed)
    for env in [*servers, *clients]:
        _no_secrets(env)


def test_fake_mode_gives_nobody_keys(tmp_path, monkeypatch, parent_env):
    _, gate, rec = _gate(tmp_path, monkeypatch, "fake")
    servers, worker, clients = _spawn_all(gate, rec)
    for env in [*servers, worker, *clients]:
        _no_secrets(env)


def test_key_unset_in_parent_is_absent_not_empty(tmp_path, monkeypatch, parent_env):
    monkeypatch.delenv(KEY_B)
    _, gate, rec = _gate(tmp_path, monkeypatch, "real")
    _, worker, _ = _spawn_all(gate, rec)
    assert worker[KEY_A] == VAL_A
    assert KEY_B not in worker


def test_real_mode_keys_not_in_any_argv(tmp_path, monkeypatch, parent_env):
    _, gate, rec = _gate(tmp_path, monkeypatch, "real")
    _spawn_all(gate, rec)
    for argv, _ in rec.calls:
        assert not any(s in a for a in argv for s in SENTINELS)


def _argv_sampler(stop, seen):
    while not stop.is_set():
        out = subprocess.run(["ps", "-axww", "-o", "command="], capture_output=True,
                             text=True, check=False).stdout
        seen.extend(s for s in SENTINELS if s in out)
        time.sleep(0.4)


def test_fake_run_writes_no_sentinel_anywhere(tmp_path, parent_env):
    binary = os.environ.get("TEMPORAL_BIN") or shutil.which("temporal")
    if not binary:
        pytest.skip("Temporal CLI not found")
    pytest.importorskip("temporalio")
    run_root = tmp_path / "runs"
    stop, seen = threading.Event(), []
    sampler = threading.Thread(target=_argv_sampler, args=(stop, seen), daemon=True)
    proc = subprocess.Popen(
        [sys.executable, str(ORCH), "--dispatch", "fake", "--run-root", str(run_root),
         "--timeout", "240"],
        cwd=REPO, env=dict(os.environ), stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
        text=True, start_new_session=True)
    sampler.start()
    try:
        out, _ = proc.communicate(timeout=300)
    except subprocess.TimeoutExpired:
        proc.send_signal(signal.SIGTERM)
        with contextlib.suppress(subprocess.TimeoutExpired):
            proc.wait(60)
        pytest.fail("the fake run did not finish")
    finally:
        stop.set()
        sampler.join(5)
        with contextlib.suppress(ProcessLookupError, PermissionError):
            os.killpg(proc.pid, signal.SIGKILL)
    assert not seen, f"a sentinel appeared in a process argv: {sorted(set(seen))}"
    assert not any(s in out for s in SENTINELS)
    dirs = sorted(run_root.glob("gate-fake-*"))
    assert dirs and (dirs[0] / "audit.jsonl").exists(), out[-500:]
    files = [p for p in dirs[0].rglob("*") if p.is_file()]
    assert any(p.name == "audit.jsonl" for p in files)
    for path in files:
        data = path.read_bytes()
        for s in SENTINELS:
            assert s.encode() not in data, f"{s} found in {path.name}"
