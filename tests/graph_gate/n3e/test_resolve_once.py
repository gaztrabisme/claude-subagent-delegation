"""N3e: the orchestrator resolves config, trace and secrets once; the worker discovers nothing.

Fake sentinels only; nothing real starts. The names of the resolved fields in config.json are
the builder's choice: these tests find them by what they hold (an absolute trace path) and by
behaviour (what the worker's providers, trace and redactor are).
"""

from __future__ import annotations

import ast
import asyncio
import json
import os
import sys
from pathlib import Path

import pytest

from ..n1b._util import DEMO, ORCH
from ..n1b._util import load as load_script
from ..n3._common import Shim, config_text, make_gate, worker_env
from ..n3b.test_n3_residuals import _registry_demo

SCRIPTS = ORCH.parent
REPO = ORCH.parents[2]
KEY = "N3E_KEY"
SENT = "n3e-sentinel-key-7a8b9c0d1e2f"
LIT = "n3e-literal-api-key-3c4d5e6f7a8b"
GATE_FILES = ("gate_worker.py", "gate_dispatch.py", "gate_activities.py", "gate_common.py")
DISCOVERY_CALLS = {"load", "read_config", "config_paths"}
CWD_CALLS = {("Path", "cwd"), ("os", "getcwd"), ("Path", "home")}


# ---- 1. static: no discovery in the worker side files -------------------------------------------
def _discovery_hits(path: Path) -> list[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    from_cfg = set()  # names imported from subagent.config
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and (node.module or "").endswith("config"):
            from_cfg |= {a.asname or a.name for a in node.names}
    hits = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        f = node.func
        if isinstance(f, ast.Attribute) and isinstance(f.value, ast.Name):
            if f.value.id == "config" and f.attr in DISCOVERY_CALLS:
                hits.append(f"line {node.lineno}: config.{f.attr}(...)")
            if (f.value.id, f.attr) in CWD_CALLS:
                hits.append(f"line {node.lineno}: {f.value.id}.{f.attr}()")
        if isinstance(f, ast.Name) and f.id in from_cfg and f.id in DISCOVERY_CALLS:
            hits.append(f"line {node.lineno}: {f.id}(...)")
    return hits


@pytest.mark.parametrize("name", GATE_FILES)
def test_worker_side_files_do_no_config_discovery(name):
    hits = _discovery_hits(SCRIPTS / name)
    assert not hits, (f"{name} discovers config or the working directory on its own "
                      f"({'; '.join(hits)}); it must use the fields the orchestrator resolved "
                      "into config.json")


def test_dispatcher_takes_its_settings_from_the_run_config():
    tree = ast.parse((SCRIPTS / "gate_dispatch.py").read_text(encoding="utf-8"))
    cls = next(n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == "RealDispatcher")
    init = next(n for n in cls.body if isinstance(n, ast.FunctionDef) and n.name == "__init__")
    keys = set()
    for node in ast.walk(init):
        if isinstance(node, ast.Subscript) and isinstance(node.value, ast.Name) \
                and node.value.id == "cfg" and isinstance(node.slice, ast.Constant):
            keys.add(node.slice.value)
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) \
                and isinstance(node.func.value, ast.Name) and node.func.value.id == "cfg" \
                and node.func.attr == "get" and node.args and isinstance(node.args[0],
                                                                        ast.Constant):
            keys.add(node.args[0].value)
    assert keys - {"run_dir"}, ("RealDispatcher.__init__ reads only run_dir from the run config; "
                                "the resolved config and trace must come from it")


# ---- helpers ------------------------------------------------------------------------------------
def _provider(name, **extra):
    body = "".join(f'{k} = "{v}"\n' for k, v in extra.items())
    return (f'\n[providers.{name}]\ndriver = "claude"\nbase_url = "http://127.0.0.1:1"\n'
            f'model = "m"\n{body}')


def _env(tmp_path, monkeypatch, xdg, core=""):
    """SUBAGENT_CONFIG names omlx, a gate lane (key N3E_KEY). A user config naming p1 with a literal api_key
    sits where `xdg` says: 'empty' (XDG set to a dir without one, one in HOME), 'unset' (HOME
    one only) or 'with' (XDG one only)."""
    home = tmp_path / "home"
    (home / ".config" / "subagent").mkdir(parents=True, exist_ok=True)
    named = tmp_path / "named.toml"
    named.write_text(config_text([KEY]).replace('default_provider = "omlx"\n',
                                                'default_provider = "omlx"\n' + core))
    user = _provider("p1", api_key=LIT)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("SUBAGENT_CONFIG", str(named))
    monkeypatch.setenv(KEY, SENT)
    monkeypatch.setenv("GATE_AUDIT_LOG", "restore-me")
    if xdg == "with":
        d = tmp_path / "xdg"
        (d / "subagent").mkdir(parents=True, exist_ok=True)
        (d / "subagent" / "config.toml").write_text(user)
        monkeypatch.setenv("XDG_CONFIG_HOME", str(d))
    else:
        (home / ".config" / "subagent" / "config.toml").write_text(user)
        if xdg == "empty":
            d = tmp_path / "xdg"
            d.mkdir(exist_ok=True)
            monkeypatch.setenv("XDG_CONFIG_HOME", str(d))
        else:
            monkeypatch.delenv("XDG_CONFIG_HOME", raising=False)


def _gate(tmp_path, monkeypatch, tag):
    shim = Shim()
    mod, gate = make_gate(tmp_path, monkeypatch, "real", shim, tag)
    gate.spawn("worker", "gate_worker.py")
    cfg_path = gate.run_dir / "config.json"
    cfg_path.write_text(json.dumps(gate.cfg), encoding="utf-8")  # what run() writes
    return mod, gate, shim, cfg_path


def _apply_env(monkeypatch, env):
    for k in list(os.environ):
        monkeypatch.delenv(k)
    for k, v in env.items():
        monkeypatch.setenv(k, v)


def _stub(monkeypatch, regs, boom=None):
    from subagent import runs
    from subagent.guard import supervisor
    from subagent.telemetry import trace as trace_mod

    class Reg:
        def __init__(self, settings):
            if boom is not None:
                raise boom
            self.settings = settings
            self.trace = trace_mod.open_trace(settings.trace, settings.session_root)
            regs.append(self)

        def shutdown(self):
            pass

    class Sup:
        def __init__(self, *a, **k):
            pass

    class T:
        def __init__(self, path):
            self.path = path

    monkeypatch.setattr(runs, "Registry", Reg)
    monkeypatch.setattr(supervisor, "Supervisor", Sup)
    monkeypatch.setattr(trace_mod, "Trace", T)


def _fresh(monkeypatch, tag):
    for name in ("gate_common", "gate_dispatch", "gate_activities", "gate_ledger"):
        monkeypatch.delitem(sys.modules, name, raising=False)
    return load_script(SCRIPTS / "gate_dispatch.py", f"gate_dispatch_n3e_{tag}")


def _worker_view(monkeypatch, shim, cfg_path, tag):
    """Build the real dispatcher as the worker would: its env, cwd=REPO, its config.json."""
    _apply_env(monkeypatch, worker_env(shim))
    monkeypatch.chdir(REPO)
    regs: list = []
    _stub(monkeypatch, regs)
    mod = _fresh(monkeypatch, tag)
    disp = mod.RealDispatcher(json.loads(cfg_path.read_text(encoding="utf-8")))
    secrets = sys.modules["gate_common"].secret_values()
    return regs[0], disp, secrets


# ---- 2. the worker's providers and secrets equal the orchestrator's -----------------------------
@pytest.mark.parametrize("xdg", ["empty", "unset", "with"])
def test_worker_and_orchestrator_agree_on_providers_and_secrets(tmp_path, monkeypatch, xdg):
    _env(tmp_path, monkeypatch, xdg)
    monkeypatch.chdir(tmp_path)
    _, gate, shim, cfg_path = _gate(tmp_path, monkeypatch, f"agree_{xdg}")
    raw = cfg_path.read_bytes()
    assert LIT.encode() not in raw and SENT.encode() not in raw, "a key value is in config.json"
    orch_has = LIT in gate.secrets
    reg, _, secrets = _worker_view(monkeypatch, shim, cfg_path, f"agree_{xdg}")
    providers = reg.settings.providers
    worker_has = any(getattr(c, "api_key_default", None) == LIT for c in providers.values())
    assert worker_has == orch_has, (
        f"the orchestrator {'knows' if orch_has else 'does not know'} the literal key but the "
        f"worker {'uses' if worker_has else 'does not use'} it (XDG_CONFIG_HOME {xdg})")
    if worker_has:
        assert LIT in secrets, "the worker uses a literal key its redactors do not know"
    assert SENT in secrets, "the worker's redactors do not know the environment key value"


# ---- 3. one trace path, absolute, resolved by the orchestrator ----------------------------------
def _trace_fields(cfg) -> list[str]:
    found = []

    def walk(x):
        if isinstance(x, str):
            if os.path.isabs(x) and "trace" in os.path.basename(x).lower():
                found.append(x)
        elif isinstance(x, dict):
            for v in x.values():
                walk(v)
        elif isinstance(x, list):
            for v in x:
                walk(v)
    walk(cfg)
    return found


def test_trace_path_is_resolved_once_and_carried_to_the_worker(tmp_path, monkeypatch):
    _env(tmp_path, monkeypatch, "unset", core='session_root = "rel-sessions"\n')
    a, b = tmp_path / "cwd-a", tmp_path / "cwd-b"
    a.mkdir()
    b.mkdir()
    monkeypatch.chdir(a)
    _, gate_a, shim, cfg_path = _gate(tmp_path / "one", monkeypatch, "tr_a")
    monkeypatch.chdir(b)
    _, gate_b, _, _ = _gate(tmp_path / "two", monkeypatch, "tr_b")
    fa, fb = _trace_fields(gate_a.cfg), _trace_fields(gate_b.cfg)
    assert len(fa) == 1, "config.json carries no single absolute trace path the gate resolved"
    assert fa == fb, "the resolved trace path depends on the orchestrator's working directory"
    reg, disp, _ = _worker_view(monkeypatch, shim, cfg_path, "tr")
    assert Path(reg.trace.path) == Path(fa[0]), "the worker writes a trace the gate does not scan"
    assert disp.trace_path == Path(fa[0])


# ---- 4. a failing dispatcher build is a failed outcome, redacted --------------------------------
def test_dispatcher_build_failure_is_a_redacted_failed_outcome(tmp_path, monkeypatch):
    _env(tmp_path, monkeypatch, "unset")
    monkeypatch.chdir(tmp_path)
    _, gate, shim, cfg_path = _gate(tmp_path, monkeypatch, "boom")
    _apply_env(monkeypatch, worker_env(shim))
    monkeypatch.chdir(REPO)
    _stub(monkeypatch, [], boom=RuntimeError(f"upstream said: bad key {SENT} for p0"))
    _fresh(monkeypatch, "boom")
    act = load_script(SCRIPTS / "gate_activities.py", "gate_activities_n3e_boom")
    monkeypatch.setattr(act.activity, "heartbeat", lambda *a, **k: None)
    req = {"request_id": "r1", "lane": "omlx", "root_id": "root-1", "workflow_id": "w",
           "depth": 3}
    fn = getattr(act.run_request, "__wrapped__", act.run_request)
    result = err = None
    try:
        result = asyncio.run(fn(req))
    except BaseException as exc:  # noqa: BLE001
        err = exc
    if err is not None:
        assert SENT not in f"{err!r} {err}", "the raised error carries the key value"
        pytest.fail("a failure building the real dispatcher escaped instead of a failed outcome")
    assert result["outcome"] in ("failed", "dead")
    assert SENT not in json.dumps(result, default=str)
    audit_text = gate.audit_log.read_text(encoding="utf-8") if gate.audit_log.exists() else ""
    assert SENT not in audit_text, "the key value reached the audit log"


# ---- 5. an audit log resolving outside the run dir with a value fails the report ----------------
def test_report_fails_when_the_audit_log_lives_outside_the_run_dir(tmp_path, monkeypatch, capsys):
    _env(tmp_path, monkeypatch, "unset")
    monkeypatch.chdir(tmp_path)
    _, gate, _, _ = _gate(tmp_path, monkeypatch, "out")
    gate.secrets = [SENT]
    outside = tmp_path / "shared-audit-target.jsonl"
    outside.write_text(f'{{"type":"x","v":"{SENT}"}}\n')
    before = outside.read_bytes()
    gate.audit_log.unlink(missing_ok=True)
    gate.audit_log.symlink_to(outside)
    trace = gate.run_dir / "fake_trace.jsonl"
    trace.write_text("{}\n")
    rc = gate.report(trace)
    text = "".join(capsys.readouterr())
    assert outside.read_bytes() == before, "a file outside the run dir was rewritten"
    assert SENT not in text, "the key value was printed"
    assert rc != 0, "a key value in an audit log outside the run dir did not fail the run"
    assert any("FAIL" in ln and (gate.audit_log.name in ln or outside.name in ln)
               for ln in text.splitlines()), "the leaking file is not named"


# ---- 6. the demo resolves once and its worker reads what the demo read --------------------------
def test_demo_has_one_config_resolution_and_no_cwd_lookup():
    tree = ast.parse(DEMO.read_text(encoding="utf-8"))
    loads = [n for n in ast.walk(tree) if isinstance(n, ast.Call)
             and isinstance(n.func, ast.Attribute) and isinstance(n.func.value, ast.Name)
             and n.func.value.id == "config" and n.func.attr in DISCOVERY_CALLS]
    cwd = [n for n in ast.walk(tree) if isinstance(n, ast.Call)
           and isinstance(n.func, ast.Attribute) and isinstance(n.func.value, ast.Name)
           and (n.func.value.id, n.func.attr) in CWD_CALLS]
    assert len(loads) == 1, f"the demo resolves config {len(loads)} times; it must be once"
    assert not cwd, "the demo resolves a path from the working directory or home"


def _child_reads_literal(env) -> bool:
    files = []
    xdg = env.get("XDG_CONFIG_HOME", "").strip()
    base = Path(xdg).expanduser() if xdg else Path(env.get("HOME", "/nonexistent")) / ".config"
    files.append(base / "subagent" / "config.toml")
    if env.get("SUBAGENT_CONFIG", "").strip():
        files.append(Path(env["SUBAGENT_CONFIG"]).expanduser())
    return any(p.is_file() and LIT in p.read_text(encoding="utf-8") for p in files)


@pytest.mark.parametrize("xdg", ["empty", "unset", "with"])
def test_demo_children_read_the_user_config_the_demo_read(tmp_path, monkeypatch, xdg):
    _env(tmp_path, monkeypatch, xdg)
    mod, args, rec = _registry_demo(tmp_path, monkeypatch, [KEY], f"n3e_{xdg}")
    # _registry_demo rewrote SUBAGENT_CONFIG and HOME; put the user config back in place
    _env(tmp_path, monkeypatch, xdg)
    demo = mod.Demo(args)
    reads = _child_reads_literal(demo.env)
    assert reads == (LIT in demo.secrets), (
        f"the demo's child {'reads' if reads else 'does not read'} the literal key but the "
        f"demo's redactor {'knows' if LIT in demo.secrets else 'does not know'} it "
        f"(XDG_CONFIG_HOME {xdg})")
    assert SENT in demo.secrets
    assert LIT not in json.dumps(demo.env) and SENT not in json.dumps(
        {k: v for k, v in demo.env.items() if k != KEY})
