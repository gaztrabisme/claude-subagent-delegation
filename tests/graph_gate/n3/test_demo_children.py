"""N3: run_demo.py children get an explicit env, and its normal-exit cleanup cannot be cut short."""

from __future__ import annotations

import shutil
import signal
import subprocess
import threading
import time
import types
from argparse import Namespace

import pytest

from ..n1b._util import DEMO, load
from ._common import config_text

KA, KB, OTHER = "GATE_N3_DEMO_A", "GATE_N3_DEMO_B", "GATE_N3_DEMO_OTHER"
VA, VB, VO = "n3-demo-A-0a1b2c3d", "n3-demo-B-4e5f6a7b", "n3-demo-O-8c9d0e1f"
ALLOW = {"PATH", "HOME", "LANG", "TERM", "TMPDIR", "LC_ALL", "LC_CTYPE", "USER", "LOGNAME",
         "SHELL", "TZ", "PYTHONUNBUFFERED", "PYTHONPATH"}
INHERITED = "<inherited>"


class Rec:
    def __init__(self):
        self.calls: list[tuple[list[str], object]] = []

    @staticmethod
    def _env(kw):
        env = kw.get("env")
        return INHERITED if env is None else dict(env)

    def popen(self, argv, *a, **kw):
        self.calls.append(([str(x) for x in argv], self._env(kw)))
        return types.SimpleNamespace(pid=987653, returncode=None, poll=lambda: None,
                                     wait=lambda *a, **k: 0, kill=lambda: None)

    def run(self, argv, *a, **kw):
        self.calls.append(([str(x) for x in argv], self._env(kw)))
        return types.SimpleNamespace(returncode=0, stdout='{"ok": true, "root_run_id": "r"}',
                                     stderr="")


@pytest.fixture
def parent(tmp_path, monkeypatch):
    home = tmp_path / "home"
    home.mkdir()
    cfg = tmp_path / "demo-cfg.toml"
    cfg.write_text(config_text([KA, KB]))
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("SUBAGENT_CONFIG", str(cfg))
    monkeypatch.setenv(KA, VA)
    monkeypatch.setenv(KB, VB)
    monkeypatch.setenv(OTHER, VO)
    return cfg


def _demo(tmp_path, monkeypatch, dispatcher, tag):
    mod = load(DEMO, f"run_demo_n3_{tag}")
    here = tmp_path / "demo_here"
    shutil.copytree(DEMO.parent, here, ignore=shutil.ignore_patterns(".runs", "__pycache__"))
    monkeypatch.setattr(mod, "HERE", here)
    rec = Rec()
    proxy = types.SimpleNamespace(**{k: getattr(subprocess, k) for k in dir(subprocess)
                                     if not k.startswith("__")})
    proxy.Popen, proxy.run = rec.popen, rec.run
    monkeypatch.setattr(mod, "subprocess", proxy)
    args = Namespace(dispatcher=dispatcher, provider="omlx", budget=0.5, max_minutes=1.0)
    return mod, mod.Demo(args), rec


def _values(env):
    return set(env.values())


@pytest.mark.parametrize("dispatcher", ["fake", "registry"])
def test_demo_children_get_explicit_env(tmp_path, monkeypatch, parent, dispatcher):
    mod, demo, rec = _demo(tmp_path, monkeypatch, dispatcher, dispatcher)
    demo.setup()
    demo.cli("status", "r", check=False)
    if dispatcher == "fake":
        monkeypatch.setattr(demo, "worker_pids", lambda: [987653])
        demo.start_fake_worker()
        assert any("worker" in argv for argv, _ in rec.calls), "no worker was started"
    assert rec.calls
    for argv, env in rec.calls:
        assert env != INHERITED, f"{argv[:6]}: env not passed (child inherits the parent's)"
        assert OTHER not in env and VO not in _values(env)
        if dispatcher == "fake":
            assert KA not in env and KB not in env
            assert not _values(env) & {VA, VB}
            assert set(env) <= ALLOW | {"SUBAGENT_CONFIG"}, sorted(set(env) - ALLOW)
        else:
            assert env.get(KA) == VA and env.get(KB) == VB
            assert env["SUBAGENT_CONFIG"] == str(parent)
            assert set(env) <= ALLOW | {KA, KB, "SUBAGENT_CONFIG"}, sorted(set(env) - ALLOW)


# 6. cleanup on the normal exit path ----------------------------------------------------------------
@pytest.mark.parametrize("sig", [signal.SIGTERM, signal.SIGHUP, signal.SIGINT])
def test_normal_exit_cleanup_is_not_interruptible(tmp_path, monkeypatch, parent, sig):
    assert threading.current_thread() is threading.main_thread()
    mod, demo, _ = _demo(tmp_path, monkeypatch, "fake", f"clean_{sig.name}")
    got: list[int] = []
    saved = {s: signal.signal(s, lambda n, f: got.append(n))
             for s in (signal.SIGTERM, signal.SIGHUP, signal.SIGINT)}
    state = {"calls": 0, "done": False}

    def cleanup():
        state["calls"] += 1
        import os
        os.kill(os.getpid(), sig)  # a signal arrives while cleanup runs
        end = time.monotonic() + 0.3
        while time.monotonic() < end:
            time.sleep(0.02)
        state["done"] = True

    def cli(*argv, check=True):
        if argv[0] == "start":
            return {"ok": True, "root_run_id": "r"}
        return {"ok": True, "state": "completed", "nodes": {}, "journal": []}

    monkeypatch.setattr(demo, "setup", lambda: None)
    monkeypatch.setattr(demo, "start_fake_worker", lambda: None)
    monkeypatch.setattr(demo, "cli", cli)
    monkeypatch.setattr(demo, "cleanup", cleanup)
    monkeypatch.setattr(demo, "report", lambda *a, **k: 0)
    monkeypatch.setattr(mod.time, "sleep", lambda s: None)
    demo.args.max_minutes = 1.0
    try:
        try:
            rc = demo.run()
        except SystemExit as exc:  # on_signal fired inside cleanup
            rc = f"SystemExit({exc.code})"
        assert state["done"], f"cleanup was cut short by {sig.name} (run returned {rc!r})"
        assert state["calls"] == 1
    finally:
        for s, h in saved.items():
            signal.signal(s, h)
