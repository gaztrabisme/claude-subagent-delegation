"""N3b: the N3 review's non-blocking findings (fake sentinels only; nothing real starts)."""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import shutil
import signal
import subprocess
import sys
import threading
import types
from argparse import Namespace

import pytest

from ..n1b._util import DEMO, load
from ..n3._common import Shim, all_bytes, config_text, make_gate, settle, setup_env
from ..n3.test_demo_children import Rec

KA, KB = "GATE_N3B_KEY_A", "GATE_N3B_KEY_B"
VA, VB = "n3b-sentinel-A-5d41402a", "n3b-sentinel-B-7b8f31c0"
LITERAL = "n3b-literal-api-key-c3d4e5f6"
SIGS = (signal.SIGTERM, signal.SIGHUP, signal.SIGINT)


def _no_value_on_disk(root, values):
    for path, data in all_bytes(root):
        for v in values:
            raw = v if isinstance(v, bytes) else v.encode()
            assert raw not in data, f"a secret value is on disk in {path.name}"


class ScriptShim(Shim):
    """A gate_worker.py spawn really runs `script` (argv[1:] = args); everything else is inert."""

    def __init__(self, script, args=()):
        super().__init__()
        self.script, self.args = script, list(args)

    def popen(self, argv, *a, **kw):
        argv = [str(x) for x in argv]
        if any(x.endswith("gate_worker.py") for x in argv):
            self.calls.append((argv, self._env(kw)))
            proc = subprocess.Popen([sys.executable, "-c", self.script, *self.args],
                                    **{**kw, "cwd": None})
            self.real.append(proc)
            return proc
        return super().popen(argv, *a, **kw)


# 1. demo: a signal at the very start of the finally path -------------------------------------------
def test_demo_signal_at_start_of_finally_still_cleans_up(tmp_path, monkeypatch):
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.delenv("SUBAGENT_CONFIG", raising=False)
    mod = load(DEMO, "run_demo_n3b_fin")
    demo = mod.Demo(Namespace(dispatcher="fake", provider="omlx", budget=0.5, max_minutes=1.0))
    armed = {"on": False, "fired": False}
    real_signal = signal

    def fire():
        if armed["on"] and not armed["fired"]:
            armed["fired"] = True  # the handler's exception, as a signal would raise it
            raise SystemExit(143)

    proxy = types.SimpleNamespace(**{k: getattr(real_signal, k) for k in dir(real_signal)
                                     if not k.startswith("__")})

    def pthread_sigmask(how, sigs):
        if how == real_signal.SIG_BLOCK:
            fire()
        return real_signal.pthread_sigmask(how, sigs)

    def sig_signal(sig, handler):
        if handler == real_signal.SIG_IGN:
            fire()
        return real_signal.signal(sig, handler)

    proxy.pthread_sigmask, proxy.signal = pthread_sigmask, sig_signal
    monkeypatch.setattr(mod, "signal", proxy)
    calls = []

    def cli(*argv, check=True):
        if argv[0] == "start":
            return {"ok": True, "root_run_id": "r"}
        return {"ok": True, "state": "completed", "nodes": {}, "journal": []}

    def report(*a, **k):
        armed["on"] = True  # from here the next signal-related call is "the signal arriving"
        return 0

    monkeypatch.setattr(demo, "setup", lambda: None)
    monkeypatch.setattr(demo, "start_fake_worker", lambda: None)
    monkeypatch.setattr(demo, "cli", cli)
    monkeypatch.setattr(demo, "report", report)
    monkeypatch.setattr(demo, "cleanup", lambda: calls.append(1))
    monkeypatch.setattr(mod.time, "sleep", lambda s: None)
    saved = {s: signal.getsignal(s) for s in SIGS}
    try:
        with contextlib.suppress(SystemExit):
            demo.run()
    finally:
        for s, h in saved.items():
            signal.signal(s, h)
    assert armed["fired"], "the test never reached the finally path"
    assert calls == [1], f"cleanup ran {len(calls)} times after a signal at the start of finally"


# 2. gate: the pump thread starts with the gate's signals blocked ---------------------------------------
def test_pump_thread_has_signals_blocked(tmp_path, monkeypatch):
    setup_env(tmp_path, monkeypatch, {KA: VA})
    shim = Shim(echo_names=[KA])
    seen: dict[str, set] = {}
    try:
        mod, gate = make_gate(tmp_path, monkeypatch, "real", shim, "pump")
        real_redact = gate.redact

        def redact(text):
            if threading.current_thread() is not threading.main_thread():
                seen.setdefault("mask", set(signal.pthread_sigmask(signal.SIG_BLOCK, [])))
            return real_redact(text)

        monkeypatch.setattr(gate, "redact", redact)
        gate.spawn("worker", "gate_worker.py")
        for p in shim.real:
            p.wait(20)
        assert settle(gate)
        assert "mask" in seen, "the pump thread never redacted a line"
        missing = [s.name for s in SIGS if s not in seen["mask"]]
        assert not missing, f"the pump thread receives {missing}: a later Popen can lose its pid"
    finally:
        shim.reap()


# 3. worker-side audit and trace writes carry no key value after the run ---------------------------------
def test_real_worker_path_audit_and_trace_have_no_sentinel(tmp_path, monkeypatch):
    pytest.importorskip("temporalio")
    setup_env(tmp_path, monkeypatch, {KA: VA, KB: VB})
    mod, gate = make_gate(tmp_path, monkeypatch, "real", Shim(), "wk")
    assert VA in gate.secrets and VB in gate.secrets
    cfg = dict(gate.cfg, dispatch="fake")  # the worker's fake dispatch path, same audit/trace
    (gate.run_dir / "config.json").write_text(json.dumps(cfg))
    trace = gate.run_dir / "fake_trace.jsonl"
    monkeypatch.setenv("GATE_CONFIG", str(gate.run_dir / "config.json"))
    monkeypatch.setenv("GATE_AUDIT_LOG", str(gate.audit_log))
    for n, v in ((KA, VA), (KB, VB)):  # the worker holds the keys
        monkeypatch.setenv(n, v)
    import gate_activities
    import gate_dispatch

    async def leaky(req, attempt, cfg):
        gate_dispatch._append_line(trace, {
            "schema": 3, "kind": "run", "run_id": f"fake-{VA}", "provider": req["lane"],
            "state": "completed_unverified", "error": f"provider said {VB}",
            "cost": {"provider_usd": 0.0, "kind": "local", "note": VA}})
        return {"outcome": f"failed: auth {VA} rejected", "run_id": f"run-{VB}",
                "cost_usd": 0.0, "verified": False}

    monkeypatch.setattr(gate_activities, "fake_dispatch", leaky)
    monkeypatch.setattr(gate_activities.activity, "heartbeat", lambda *a, **k: None)
    req = {"request_id": "n3b-r001", "lane": "deepseek", "root_id": "root-1",
           "workflow_id": "root-1/l2-00/l3-0", "depth": 3}
    asyncio.run(gate_activities.run_request.__wrapped__(req)
                if hasattr(gate_activities.run_request, "__wrapped__")
                else gate_activities.run_request(req))
    assert gate.audit_log.exists() and trace.exists()
    gate.report(trace)  # the orchestrator's last step; a scrub may live here
    for path in (gate.audit_log, trace):
        data = path.read_bytes()
        assert VA.encode() not in data and VB.encode() not in data, \
            f"a key value is in {path.name} after the run"


# 4. a literal api_key in the config is a secret ----------------------------------------------------------
def test_literal_api_key_is_redacted(tmp_path, monkeypatch):
    home = tmp_path / "home"
    home.mkdir()
    cfg = tmp_path / "lit.toml"
    cfg.write_text('[core]\ndefault_provider = "p0"\n\n[providers.p0]\ndriver = "claude"\n'
                   f'base_url = "http://127.0.0.1:1"\nmodel = "m"\napi_key = "{LITERAL}"\n')
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("SUBAGENT_CONFIG", str(cfg))
    monkeypatch.setenv("GATE_AUDIT_LOG", "restore-me")
    script = ("import sys\nprint('ERROR provider rejected ' + sys.argv[1], flush=True)\n"
              "print('marker-worker-done', flush=True)\n")
    shim = ScriptShim(script, [LITERAL])
    try:
        mod, gate = make_gate(tmp_path, monkeypatch, "real", shim, "lit")
        gate.spawn("worker", "gate_worker.py")
        for p in shim.real:
            p.wait(20)
        assert settle(gate), "the worker output never reached worker.log"
        gate.ingest_errors()
        assert "runtime_error" in gate.audit_log.read_text()
        _no_value_on_disk(tmp_path / "runs", [LITERAL])
    finally:
        shim.reap()


# 5. XDG_CONFIG_HOME: the gate's key lookup and the worker's config agree ----------------------------------
def test_xdg_config_home_lookup_matches_worker(tmp_path, monkeypatch):
    home = tmp_path / "home"
    home.mkdir()
    xdg = tmp_path / "xdg"
    (xdg / "subagent").mkdir(parents=True)
    (xdg / "subagent" / "config.toml").write_text(config_text([KA]))
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(xdg))
    monkeypatch.delenv("SUBAGENT_CONFIG", raising=False)
    monkeypatch.setenv(KA, VA)
    monkeypatch.setenv("GATE_AUDIT_LOG", "restore-me")
    shim = Shim()
    try:
        mod, gate = make_gate(tmp_path, monkeypatch, "real", shim, "xdg")
    except (Exception, SystemExit):  # refusing the mismatch is allowed; nothing may have started
        assert not shim.calls
        return
    gate.spawn("worker", "gate_worker.py")
    env = worker_env_of(shim)
    if KA in env:  # the key was passed because the user config under XDG named it ...
        assert env.get("XDG_CONFIG_HOME") == str(xdg), \
            "the key name came from XDG_CONFIG_HOME but the worker will read ~/.config instead"


def worker_env_of(shim):
    return next(e for argv, e in shim.calls if any(a.endswith("gate_worker.py") for a in argv))


# 6. non-UTF-8 bytes ------------------------------------------------------------------------------------------
BYTES_ECHO = (
    "import os, sys\n"
    "out = sys.stdout.buffer\n"
    "out.write(b'Traceback (most recent call last) \\xff\\xfe bad ' + os.environb[b'GATE_N3B_BAD']"
    " + b' tail\\n')\n"
    "out.write(b'marker-worker-done\\n')\n"
    "out.flush()\n"
)


def test_non_utf8_value_and_output_do_not_crash(tmp_path, monkeypatch):
    bad = "n3b-bad-\udcff\udcfe-key-91e2"
    setup_env(tmp_path, monkeypatch, {"GATE_N3B_BAD": bad})
    shim = ScriptShim(BYTES_ECHO)
    try:
        mod, gate = make_gate(tmp_path, monkeypatch, "real", shim, "bytes")
        gate.spawn("worker", "gate_worker.py")
        for p in shim.real:
            p.wait(20)
        assert settle(gate), "the pump died on a non-UTF-8 key value; the log is empty"
        gate.ingest_errors()  # must not raise
        _no_value_on_disk(tmp_path / "runs", [os.fsencode(bad)])
    finally:
        shim.reap()


# 7. demo registry mode ---------------------------------------------------------------------------------------
def _registry_demo(tmp_path, monkeypatch, names, tag, extra=None):
    home = tmp_path / "home"
    home.mkdir(exist_ok=True)
    cfg = tmp_path / f"{tag}.toml"
    cfg.write_text(config_text(names))
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("SUBAGENT_CONFIG", str(cfg))
    for k, v in (extra or {}).items():
        monkeypatch.setenv(k, v)
    mod = load(DEMO, f"run_demo_n3b_{tag}")
    here = tmp_path / "demo_here"
    shutil.copytree(DEMO.parent, here, ignore=shutil.ignore_patterns(".runs", "__pycache__"))
    monkeypatch.setattr(mod, "HERE", here)
    rec = Rec()
    proxy = types.SimpleNamespace(**{k: getattr(subprocess, k) for k in dir(subprocess)
                                     if not k.startswith("__")})
    proxy.Popen, proxy.run = rec.popen, rec.run
    monkeypatch.setattr(mod, "subprocess", proxy)
    args = Namespace(dispatcher="registry", provider="omlx", budget=0.5, max_minutes=1.0)
    return mod, args, rec


@pytest.mark.parametrize("name", ["PATH", "HOME", "TZ"])
def test_demo_key_name_colliding_with_allowlist_is_refused(tmp_path, monkeypatch, name):
    value = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"),
             "HOME": str(tmp_path / "home")}.get(name, "UTC")
    mod, args, rec = _registry_demo(tmp_path, monkeypatch, [name], f"col_{name}",
                                    extra={name: value})
    with pytest.raises((Exception, SystemExit)) as exc:
        mod.Demo(args)
    assert name in str(exc.value), "the refusal does not name the colliding variable"
    assert not rec.calls


@pytest.mark.parametrize("stdout,stderr", [
    (f"boom {VA}", f"trace {VB}"),
    (json.dumps({"ok": False, "error": {"code": "x", "message": f"rejected {VA} and {VB}"}}), ""),
])
def test_demo_cli_failure_output_is_redacted(tmp_path, monkeypatch, capsys, stdout, stderr):
    mod, args, rec = _registry_demo(tmp_path, monkeypatch, [KA, KB], "fail",
                                    extra={KA: VA, KB: VB})
    demo = mod.Demo(args)

    def run(argv, *a, **kw):
        return types.SimpleNamespace(returncode=1, stdout=stdout, stderr=stderr)

    monkeypatch.setattr(demo.__class__.__module__ and mod.subprocess, "run", run)
    with pytest.raises(SystemExit) as exc:
        demo.cli("status", "r")
    out = capsys.readouterr()
    shown = f"{exc.value} {exc.value.code} {out.out} {out.err}"
    assert VA not in shown and VB not in shown, "a key value was printed on a CLI failure"
