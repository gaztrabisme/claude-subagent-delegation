"""N3 helpers: fake-sentinel config, gate builder with a recording/real-fake-worker shim."""

from __future__ import annotations

import contextlib
import os
import signal
import subprocess
import sys
import time
import types
from argparse import Namespace

from ..n1b._util import ORCH, load

LONG_ECHO = (
    "import os, sys\n"
    "for n in sys.argv[1:]:\n"
    "    v = os.environ.get(n, '')\n"
    "    print('ERROR provider rejected ' + v, flush=True)\n"
    "    print('stderr echo ' + v, file=sys.stderr, flush=True)\n"
    "print('marker-worker-done', flush=True)\n"
)


# The gate's lanes (lane_caps); only their providers' api_key_env names are forwarded to the worker (TCR-N3-port r5).
LANE_NAMES = ("omlx", "deepseek")


def config_text(names, default="omlx"):
    """The first names are declared as the gate's lane providers, the rest under other names."""
    parts = [f'[core]\ndefault_provider = "{default}"\n']
    for i, name in enumerate(names):
        pname = LANE_NAMES[i] if i < len(LANE_NAMES) else f"p{i}"
        parts.append(f'\n[providers.{pname}]\ndriver = "claude"\nbase_url = "http://127.0.0.1:1"\n'
                     f'model = "m"\napi_key_env = "{name}"\n')
    return "".join(parts)


def setup_env(tmp_path, monkeypatch, values, extra_parent=None, name="cfg.toml"):
    """values: {env name: fake value}; every name is declared in the SUBAGENT_CONFIG file."""
    home = tmp_path / "home"
    home.mkdir(exist_ok=True)
    cfg = tmp_path / name
    cfg.write_text(config_text(list(values)))
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("SUBAGENT_CONFIG", str(cfg))
    for k, v in {**values, **(extra_parent or {})}.items():
        monkeypatch.setenv(k, v)
    monkeypatch.setenv("GATE_AUDIT_LOG", "restore-me")
    return cfg


class Shim:
    """Records every Popen/run. A gate_worker.py spawn really runs the echo worker."""

    def __init__(self, echo_names=()):
        self.calls: list[tuple[list[str], object]] = []
        self.real: list[subprocess.Popen] = []
        self.echo_names = list(echo_names)

    @staticmethod
    def _env(kw):
        env = kw.get("env")
        return "<inherited>" if env is None else dict(env)

    def popen(self, argv, *a, **kw):
        argv = [str(x) for x in argv]
        self.calls.append((argv, self._env(kw)))
        if self.echo_names and any(x.endswith("gate_worker.py") for x in argv):
            proc = subprocess.Popen([sys.executable, "-c", LONG_ECHO, *self.echo_names],
                                    **{**kw, "cwd": None})
            self.real.append(proc)
            return proc
        return types.SimpleNamespace(pid=987654, returncode=None, poll=lambda: None,
                                     wait=lambda *a, **k: 0, kill=lambda: None)

    def run(self, argv, *a, **kw):
        self.calls.append(([str(x) for x in argv], self._env(kw)))
        return types.SimpleNamespace(returncode=0, stdout="", stderr="")

    def reap(self):
        for p in self.real:
            with contextlib.suppress(OSError):
                os.killpg(p.pid, signal.SIGKILL)
            with contextlib.suppress(Exception):
                p.wait(5)


def make_gate(tmp_path, monkeypatch, dispatch, shim, tag, mod=None):
    mod = mod or load(ORCH, f"orchestrate_n3_{tag}")
    proxy = types.SimpleNamespace(**{k: getattr(subprocess, k) for k in dir(subprocess)
                                     if not k.startswith("__")})
    proxy.Popen = shim.popen
    proxy.run = shim.run
    monkeypatch.setattr(mod, "subprocess", proxy)
    args = Namespace(run_root=str(tmp_path / "runs"), dispatch=dispatch, port=45996,
                     omlx_estimate=0.0, deepseek_estimate=0.05, budget_cap=0.3,
                     deepseek_total=20, trace=None, timeout=5.0)
    gate = mod.Gate(args)

    async def no_health(*a, **k):
        return None
    monkeypatch.setattr(gate, "_health", no_health)
    return mod, gate


def worker_env(shim):
    return next(e for argv, e in shim.calls if any(a.endswith("gate_worker.py") for a in argv))


def settle(gate, marker=b"marker-worker-done", timeout=15.0):
    """Wait until the echo worker's output reached worker.log (or time out)."""
    end = time.monotonic() + timeout
    path = gate.run_dir / "worker.log"
    while time.monotonic() < end:
        if path.exists() and marker in path.read_bytes():
            return True
        time.sleep(0.1)
    return False


def all_bytes(root):
    for p in sorted(root.rglob("*")):
        if p.is_file():
            yield p, p.read_bytes()
