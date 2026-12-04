"""N3f: the non-blocking notes of the N3e review and the builder's left-alone list (spec: SPEC.md).

Real mode stays barred. Nothing here starts a real provider, Temporal or a process of the gate; the real-mode
objects (Gate, RealDispatcher, run_demo's Demo) are only constructed, as the earlier locked tests do."""
from __future__ import annotations

import ast
import hashlib
import json
import os
import re
import stat
import sys
import threading
from pathlib import Path

import pytest

from ..n1b._util import ORCH
from ..n1b._util import load as load_script
from ..n3._common import Shim, config_text, make_gate, setup_env
from ..n3.test_demo_children import _demo

SCRIPTS = ORCH.parent
REPO = ORCH.parents[2]
KEY = "N3F_KEY"
VAL = 'n3f-secret-with"quote\\and-slash-1a2b3c'  # JSON-escaping changes it: the escaped form differs


def _fresh(monkeypatch, name: str, tag: str):
    for mod in ("gate_common", "gate_dispatch", "gate_activities", "gate_ledger"):
        monkeypatch.delitem(sys.modules, mod, raising=False)
    return load_script(SCRIPTS / f"{name}.py", f"{name}_n3f_{tag}")


# ---- 1. demo: XDG_CONFIG_HOME is resolved the same way by the demo and by its child (note 1) -------------------


def _user_config(path: Path, name: str, literal: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f'[providers.{name}]\ndriver = "claude"\nbase_url = "http://127.0.0.1:1"\nmodel = "m"\n'
                    f'api_key = "{literal}"\n')
    return path


def _child_user_file(demo, monkeypatch, home: Path) -> Path:
    """The user config file the demo's child reads: the lookup applied to the child's own environment."""
    from subagent import config

    for name in ("XDG_CONFIG_HOME", "SUBAGENT_CONFIG"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("HOME", demo.env.get("HOME", str(home)))
    if "XDG_CONFIG_HOME" in demo.env:
        monkeypatch.setenv("XDG_CONFIG_HOME", demo.env["XDG_CONFIG_HOME"])
    return config.config_paths(None)[0]


@pytest.mark.parametrize("variant", ["whitespace_only", "padded_with_config", "padded_without_config", "clean"])
def test_demo_and_its_child_read_the_same_user_config(tmp_path, monkeypatch, variant):
    home = tmp_path / "home"
    home.mkdir()
    lit_home, lit_xdg = "n3f-home-literal-1a2b3c", "n3f-xdg-literal-4d5e6f"
    _user_config(home / ".config" / "subagent" / "config.toml", "homelit", lit_home)
    xdg = tmp_path / "xdgdir"
    if variant in ("padded_with_config", "clean"):
        _user_config(xdg / "subagent" / "config.toml", "xdglit", lit_xdg)
    else:
        xdg.mkdir()
    raw = {"whitespace_only": "   ", "padded_with_config": f"  {xdg}  ", "padded_without_config": f"  {xdg}  ",
           "clean": str(xdg)}[variant]
    named = tmp_path / "named.toml"
    named.write_text(config_text(["N3F_DEMO_KEY"]))
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("SUBAGENT_CONFIG", str(named))
    monkeypatch.setenv("XDG_CONFIG_HOME", raw)
    monkeypatch.setenv("N3F_DEMO_KEY", "n3f-demo-key-value-7a8b9c")
    _mod, demo, _rec = _demo(tmp_path, monkeypatch, "registry", f"xdg_{variant}")
    secrets = set(demo.secrets)
    child_file = _child_user_file(demo, monkeypatch, home)
    assert child_file.is_file(), f"the child's user config {child_file} does not exist"
    child_literal = re.search(r'api_key = "([^"]+)"', child_file.read_text()).group(1)
    assert child_literal in secrets, (
        f"the child reads {child_file} (literal not in the demo's secrets): the demo resolved a different "
        f"config for XDG_CONFIG_HOME={raw!r}")
    assert child_literal in {lit_home, lit_xdg}


# ---- 2. config file drift: a sha256 per resolved file, checked by the worker (note 4) --------------------------


def _real_gate(tmp_path, monkeypatch, tag, values=None):
    setup_env(tmp_path, monkeypatch, values or {KEY: "n3f-key-value-2b3c4d5e"})
    monkeypatch.delenv("GATE_CONFIG", raising=False)
    mod, gate = make_gate(tmp_path, monkeypatch, "real", Shim(), tag)
    cfg_file = gate.run_dir / "config.json"  # TCR-N3f-3: the Gate's own file, not the parent's GATE_CONFIG
    return mod, gate, json.loads(cfg_file.read_text())


def test_config_json_records_a_sha256_of_each_resolved_file(tmp_path, monkeypatch):
    _mod, _gate, cfg = _real_gate(tmp_path, monkeypatch, "h1")
    paths = [Path(p) for p in cfg["config_paths"] if Path(p).is_file()]
    assert paths, "the resolved config has no existing file"
    text = json.dumps(cfg)
    for path in paths:
        assert hashlib.sha256(path.read_bytes()).hexdigest() in text, \
            f"config.json holds no sha256 of {path.name}"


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


def test_dispatcher_accepts_unchanged_config_files(tmp_path, monkeypatch):
    _mod, _gate, cfg = _real_gate(tmp_path, monkeypatch, "h2")
    _stub_registry(monkeypatch)
    disp = _fresh(monkeypatch, "gate_dispatch", "h2")
    disp.RealDispatcher(cfg)  # the control: an unchanged file is fine


@pytest.mark.parametrize("change", ["appended", "literal_added", "removed"])
def test_dispatcher_refuses_a_config_file_changed_after_resolution(tmp_path, monkeypatch, change):
    _mod, _gate, cfg = _real_gate(tmp_path, monkeypatch, f"h3{change}")
    _stub_registry(monkeypatch)
    disp = _fresh(monkeypatch, "gate_dispatch", f"h3{change}")
    target = Path(next(p for p in cfg["config_paths"] if Path(p).is_file()))
    if change == "appended":
        target.write_text(target.read_text() + "\n# edited after the orchestrator read it\n")
    elif change == "literal_added":
        target.write_text(target.read_text() + '\n[providers.sneak]\ndriver = "claude"\n'
                          'base_url = "http://127.0.0.1:1"\nmodel = "m"\napi_key = "n3f-late-literal-9f8e7d"\n')
    else:
        target.unlink()
    with pytest.raises(Exception) as err:  # noqa: PT011 - any refusal; the type is the builder's choice
        disp.RealDispatcher(cfg)
    assert "n3f-late-literal" not in str(err.value)


# ---- 3. report() scans every regular run-dir file except the two databases (note 5) ----------------------------


def _escaped(value: str) -> str:
    return json.dumps(value)[1:-1]


def _scan_gate(tmp_path, monkeypatch, tag):
    setup_env(tmp_path, monkeypatch, {KEY: VAL})
    mod, gate = make_gate(tmp_path, monkeypatch, "real", Shim(), tag)
    gate.audit_log.write_text('{"type":"x"}\n')
    trace = gate.run_dir / "fake_trace.jsonl"
    trace.write_text("{}\n")
    return gate, trace


def test_report_fails_on_a_value_in_any_run_dir_file(tmp_path, monkeypatch, capsys):
    gate, trace = _scan_gate(tmp_path, monkeypatch, "s1")
    d = gate.run_dir
    (d / "workspaces" / "r1-a1").mkdir(parents=True)
    files = {
        d / "server.log": f"boot {VAL}\n".encode(),
        d / "client-root-2.log": f'{{"error":"{_escaped(VAL)}"}}\n'.encode(),
        d / "signal.log": f"signal {VAL}".encode(),
        d / "workspaces" / "r1-a1" / "out.txt": f"out {VAL}\n".encode(),
    }
    for path, data in files.items():
        path.write_bytes(data)
    rc = gate.report(trace)
    text = "".join(capsys.readouterr())
    assert rc != 0, "report() passed with a key value in a run-dir file"
    for path in files:
        data = path.read_bytes()
        gone = VAL.encode() not in data and _escaped(VAL).encode() not in data
        assert gone or path.name in text, f"{path.name} still holds the value and was not reported"
    assert VAL not in text and _escaped(VAL) not in text


def test_report_does_not_scan_the_two_databases(tmp_path, monkeypatch, capsys):
    gate, trace = _scan_gate(tmp_path, monkeypatch, "s2")
    blobs = {}
    for name in ("ledger.sqlite3", "temporal.db"):
        path = gate.run_dir / name
        path.write_bytes(b"SQLite format 3\0" + VAL.encode() + b"\0binary")
        blobs[path] = path.read_bytes()
    rc = gate.report(trace)
    capsys.readouterr()
    assert rc == 0, "report() failed on a value that is only in a database"
    for path, data in blobs.items():
        assert path.read_bytes() == data, f"{path.name} was rewritten"


# ---- 4. short literals are skipped and reported by provider name (note 7) --------------------------------------


def test_skipped_short_literal_is_reported_by_provider_name_never_by_value(tmp_path, monkeypatch, capsys):
    short, long_ = "xq7", "n3f-long-literal-1a2b3c4d"
    cfg = tmp_path / "lits.toml"
    cfg.write_text(config_text([KEY]) +
                   f'\n[providers.localprov]\ndriver = "claude"\nbase_url = "http://127.0.0.1:1"\nmodel = "m"\n'
                   f'api_key = "{short}"\n'
                   f'\n[providers.bigprov]\ndriver = "claude"\nbase_url = "http://127.0.0.1:1"\nmodel = "m"\n'
                   f'api_key = "{long_}"\n')
    setup_env(tmp_path, monkeypatch, {KEY: "n3f-key-value-2b3c4d5e"})
    monkeypatch.setenv("SUBAGENT_CONFIG", str(cfg))
    monkeypatch.delenv("GATE_CONFIG", raising=False)
    _mod, gate = make_gate(tmp_path, monkeypatch, "real", Shim(), "l1")
    seen = "".join(capsys.readouterr())
    for path in (gate.audit_log, gate.run_dir / "config.json"):  # TCR-N3f-3: the Gate's own file
        if path.exists():
            seen += path.read_text()
    assert "localprov" in seen, "the provider whose literal key was skipped is not named anywhere"
    assert short not in seen.replace("localprov", ""), "the skipped literal's value was written or printed"
    assert long_ not in seen
    assert "bigprov" not in seen, "a provider whose key IS protected was reported as skipped"
    assert short not in gate.secrets and long_ in gate.secrets


# ---- 5. no process the gate starts discovers config on its own (note 3) ---------------------------------------

DISCOVERY = {"load", "load_paths", "read_config", "config_paths"}
SOURCES = ["guard/approval_hook.py", "guard/supervisor.py", "guard/classify.py", "runs.py", "health.py",
           "telemetry/trace.py", "providers/base.py", "providers/claude.py", "providers/codex.py",
           "providers/dsh.py"]


def _discovery_calls(path: Path) -> list[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    hits = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            f = node.func
            if isinstance(f, ast.Attribute) and f.attr in DISCOVERY and isinstance(f.value, ast.Name) \
                    and f.value.id in ("config", "_config"):
                hits.append(f"{path.name}:{node.lineno} {f.value.id}.{f.attr}")
            if isinstance(f, ast.Name) and f.id in ("read_config", "config_paths", "load_paths"):
                hits.append(f"{path.name}:{node.lineno} {f.id}")
        if isinstance(node, ast.ImportFrom) and (node.module or "").endswith("config"):
            bad = [a.name for a in node.names if a.name in ("load", "read_config", "config_paths", "load_paths")]
            if bad:
                hits.append(f"{path.name}:{node.lineno} imports {bad}")
    return hits


@pytest.mark.parametrize("rel", SOURCES)
def test_gate_started_code_never_discovers_config(rel):
    """The guard hook (a process the provider CLIs start), the Supervisor and the Registry modules the worker
    builds take their Settings from the resolved file list; none of them loads config itself."""
    path = REPO / "src" / "subagent" / rel
    assert path.is_file(), rel
    assert _discovery_calls(path) == []


def test_the_guard_hook_imports_no_config_module():
    tree = ast.parse((REPO / "src/subagent/guard/approval_hook.py").read_text(encoding="utf-8"))
    names = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names += [a.name for a in node.names]
        elif isinstance(node, ast.ImportFrom):
            names.append((node.module or "") if node.level == 0 else "." * node.level + (node.module or ""))
    assert not [n for n in names if n.split(".")[-1] == "config"], names


# ---- 6. run-dir hardening ----------------------------------------------------------------------------------------


@pytest.mark.parametrize("dispatch", ["fake", "real"])
def test_run_dir_is_created_0700(tmp_path, monkeypatch, dispatch):
    if dispatch == "real":
        setup_env(tmp_path, monkeypatch, {KEY: "n3f-key-value-2b3c4d5e"})
    else:
        monkeypatch.setenv("GATE_AUDIT_LOG", "restore-me")
    old = os.umask(0o022)
    try:
        _mod, gate = make_gate(tmp_path, monkeypatch, dispatch, Shim(), f"m_{dispatch}")
    finally:
        os.umask(old)
    assert stat.S_IMODE(os.stat(gate.run_dir).st_mode) == 0o700


def test_audit_append_refuses_a_symlinked_audit_log(tmp_path, monkeypatch):
    outside = tmp_path / "outside.jsonl"
    outside.write_text("untouched\n")
    link = tmp_path / "audit.jsonl"
    link.symlink_to(outside)
    monkeypatch.setenv("GATE_AUDIT_LOG", str(link))
    monkeypatch.delenv("GATE_CONFIG", raising=False)
    common = _fresh(monkeypatch, "gate_common", "a1")
    with pytest.raises(OSError):  # ELOOP from O_NOFOLLOW; any refusal is an OSError
        common.audit("note", detail="x")
    assert outside.read_text() == "untouched\n", "audit() followed a symlink and appended to its target"


def test_log_open_refuses_a_symlinked_log(tmp_path, monkeypatch):
    monkeypatch.setenv("GATE_AUDIT_LOG", "restore-me")
    _mod, gate = make_gate(tmp_path, monkeypatch, "fake", Shim(), "a2")
    outside = tmp_path / "outside.log"
    outside.write_text("untouched\n")
    (gate.run_dir / "server.log").symlink_to(outside)
    with pytest.raises(OSError):
        handle = gate.log("server.log")
        handle.write(b"appended through a link\n")
        handle.close()
    assert outside.read_text() == "untouched\n", "Gate.log followed a symlink"


def test_pump_never_appends_through_a_symlinked_worker_log(tmp_path, monkeypatch):
    import io

    setup_env(tmp_path, monkeypatch, {KEY: "n3f-key-value-2b3c4d5e"})
    _mod, gate = make_gate(tmp_path, monkeypatch, "real", Shim(), "a3")
    outside = tmp_path / "outside-worker.log"
    outside.write_text("untouched\n")
    (gate.run_dir / "worker.log").symlink_to(outside)
    thread = threading.Thread(target=gate._pump, args=(io.BytesIO(b"worker line\n"), "worker.log"))
    thread.start()
    thread.join(10)
    assert outside.read_text() == "untouched\n", "the output pump followed a symlink"


# ---- 7. e_crash leaves no `graph worker` process (S143) ----------------------------------------------------------


def _worker_commands(marker: str) -> list[str]:
    import subprocess

    out = subprocess.run(["ps", "-axo", "pid=,command="], capture_output=True, text=True, check=False).stdout
    return [line for line in out.splitlines() if "graph" in line and "worker" in line and marker in line]


@pytest.fixture
def no_graph_worker_survives(tmp_path):
    """After the test, no `graph worker` whose command line names this test's directory is still alive."""
    import time

    yield
    end = time.monotonic() + 20
    left = _worker_commands(str(tmp_path))
    while left and time.monotonic() < end:
        time.sleep(0.5)
        left = _worker_commands(str(tmp_path))
    assert left == [], f"graph worker processes survived the test: {left}"


def test_crash_scenario_leaves_no_graph_worker(tmp_path, no_graph_worker_survives):
    import signal
    import time

    from ...graph.e_crash._cluster import Cluster, pid_alive

    cluster = Cluster(tmp_path)
    try:
        cluster.bring_up(workers=2)
        assert _worker_commands(str(tmp_path)), "the cluster started no worker (the fixture would be vacuous)"
        victim = cluster.workers[0].pid
        os.kill(victim, signal.SIGKILL)  # the crash
        end = time.monotonic() + 10
        while pid_alive(victim) and time.monotonic() < end:
            time.sleep(0.2)
        cluster.start_worker()  # the restart the crash tests do
    finally:
        cluster.close()
