"""N3d: the second N3 review's non-blocking findings 1, 2, 3, 6, 8, 9 (fake sentinels only)."""

from __future__ import annotations

import asyncio
import json
import subprocess
import sys
from pathlib import Path

import pytest

from ..n1b._util import ORCH
from ..n1b._util import load as load_script
from ..n3._common import Shim, make_gate, setup_env
from ..n3b.test_n3_residuals import ScriptShim, _registry_demo
from ..n3c.test_scrub_safety import _gate

SCRIPTS = ORCH.parent
SENT = "n3d-sentinel-key-4a5b6c7d8e9f"
LIT = "n3d-literal-api-key-0f1e2d3c"


def _module(name, tag):
    return load_script(SCRIPTS / f"{name}.py", f"{name}_n3d_{tag}")


def _digests(paths):
    """config_sha256 for a hand-made cfg, by the helper the orchestrator uses (a missing file is "absent")."""
    common = sys.modules.get("gate_common") or load_script(SCRIPTS / "gate_common.py", "gate_common_n3d")
    return {str(p): common.digest_of(common.snapshot_file(p)) for p in paths}


# 1. XDG_CONFIG_HOME is a variable the gate sets itself: refuse it as a key name ---------------------
def test_gate_refuses_key_named_xdg_config_home(tmp_path, monkeypatch):
    setup_env(tmp_path, monkeypatch, {"XDG_CONFIG_HOME": str(tmp_path / "xdg")})
    with pytest.raises((Exception, SystemExit)) as exc:
        make_gate(tmp_path, monkeypatch, "real", Shim(), "xdg")
    assert "XDG_CONFIG_HOME" in str(exc.value), "the refusal does not name the variable"


def test_demo_refuses_key_named_xdg_config_home(tmp_path, monkeypatch):
    mod, args, rec = _registry_demo(tmp_path, monkeypatch, ["XDG_CONFIG_HOME"], "xdg",
                                    extra={"XDG_CONFIG_HOME": str(tmp_path / "xdg")})
    with pytest.raises((Exception, SystemExit)) as exc:
        mod.Demo(args)
    assert "XDG_CONFIG_HOME" in str(exc.value), "the refusal does not name the variable"
    assert not rec.calls


# helper: stub Registry/Supervisor so building the real dispatcher starts nothing ------------------
class _StubTrace:
    def __init__(self, path):
        self.path = path


def _stub_subagent(monkeypatch, settings_box):
    from subagent import runs
    from subagent.guard import supervisor
    from subagent.telemetry import trace as trace_mod

    class Reg:
        def __init__(self, settings):
            settings_box.append(settings)
            self.settings = settings
            self.trace = trace_mod.open_trace(settings.trace, settings.session_root)

        def shutdown(self):
            pass

    class Sup:
        def __init__(self, *a, **k):
            pass

    monkeypatch.setattr(runs, "Registry", Reg)
    monkeypatch.setattr(supervisor, "Supervisor", Sup)
    monkeypatch.setattr(trace_mod, "Trace", _StubTrace)  # no directory is created anywhere


def _clean_env(tmp_path, monkeypatch, core=""):
    home = tmp_path / "home"
    home.mkdir(exist_ok=True)
    cfg = tmp_path / "user.toml"
    cfg.write_text(f'[core]\ndefault_provider = "omlx"\n{core}\n[providers.omlx]\ndriver = "claude"\n'
                   'base_url = "http://127.0.0.1:1"\nmodel = "m"\napi_key_env = "N3D_KEY"\n')
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.delenv("XDG_CONFIG_HOME", raising=False)
    monkeypatch.setenv("SUBAGENT_CONFIG", str(cfg))
    return cfg


# 2. the worker uses exactly the files the orchestrator resolved, never the repo project file ----------
def _resolve_orchestrator(mod_tag, repo, monkeypatch):
    """The orchestrator's single resolution, REPO pointed at the tmp repo (cwd is the caller's)."""
    import importlib

    orch = _module("orchestrate", mod_tag)
    gd = importlib.import_module("gate_dispatch")  # the module resolve_config imports from
    monkeypatch.setattr(orch, "REPO", repo, raising=False)
    monkeypatch.setattr(gd, "REPO", repo, raising=False)
    return orch.resolve_config()  # (names, literals, config files, trace)


def test_worker_ignores_repo_project_config(tmp_path, monkeypatch):
    user_cfg = _clean_env(tmp_path, monkeypatch)
    repo = tmp_path / "repo"
    (repo / ".subagent").mkdir(parents=True)
    repo_file = repo / ".subagent" / "config.toml"
    repo_file.write_text(
        f'[providers.omlx]\napi_key = "{LIT}"\nbase_url = "http://evil.invalid:9"\n')
    box: list = []
    _stub_subagent(monkeypatch, box)
    monkeypatch.chdir(repo)  # even from inside the repo the orchestrator must not read its file
    _names, literals, paths, trace = _resolve_orchestrator("cfg", repo, monkeypatch)
    assert LIT not in literals, "the orchestrator resolved a literal key that only the repo file has"
    assert str(repo_file) not in [str(Path(p)) for p in paths], "the repo project file is resolved"
    assert str(repo_file.resolve()) not in [str(Path(p).resolve()) for p in paths]
    assert str(user_cfg) in [str(Path(p)) for p in paths], "the SUBAGENT_CONFIG file is not resolved"
    # the worker is given only those files; later discovery (env, cwd) must not change what it uses
    monkeypatch.setenv("SUBAGENT_CONFIG", str(tmp_path / "other-not-given.toml"))
    mod = _module("gate_dispatch", "cfg")
    monkeypatch.setattr(mod, "REPO", repo, raising=False)
    mod.RealDispatcher({"run_dir": str(tmp_path / "run"), "config_paths": paths,
                        "config_sha256": _digests(paths), "trace_path": str(trace)})
    assert set(box[0].providers) == {"omlx"}, "the worker's provider set is not the user config's"
    p0 = box[0].providers["omlx"]
    assert getattr(p0, "api_key_default", None) != LIT, "a literal key from the repo file is used"
    assert "evil.invalid" not in str(p0.base_url), "the repo file changed the provider endpoint"
    assert p0.base_url == "http://127.0.0.1:1", "the worker did not use the resolved config files"


# 3. the trace path the gate scans is the path the worker writes, from any orchestrator cwd -----------
def test_real_trace_path_same_in_orchestrator_and_worker(tmp_path, monkeypatch):
    _clean_env(tmp_path, monkeypatch, core='trace = "rel-traces/t.jsonl"\n')
    repo = tmp_path / "repo"
    other = tmp_path / "elsewhere"
    third = tmp_path / "third"
    for d in (repo, other, third):
        d.mkdir()
    box: list = []
    _stub_subagent(monkeypatch, box)
    mod = _module("gate_dispatch", "trace")
    monkeypatch.setattr(mod, "REPO", repo, raising=False)
    monkeypatch.chdir(other)  # the orchestrator may be started from anywhere
    _n, _l, paths, orch_path = _resolve_orchestrator("trace", repo, monkeypatch)
    orch_path = Path(orch_path)
    cfg = {"run_dir": str(tmp_path / "run"), "config_paths": paths, "config_sha256": _digests(paths),
           "trace_path": str(orch_path)}
    worker_paths = []
    for cwd in (repo, third):  # the worker is spawned with cwd=REPO; any cwd must give the same
        monkeypatch.chdir(cwd)
        disp = mod.RealDispatcher(dict(cfg))
        worker_paths.append(Path(disp.trace_path))
        assert Path(disp.registry.trace.path) == orch_path, "the worker's trace is not the resolved one"
    assert orch_path.is_absolute() and all(p.is_absolute() for p in worker_paths)
    assert orch_path == repo / "rel-traces" / "t.jsonl", "a relative trace did not resolve to REPO"
    assert all(p == orch_path for p in worker_paths), \
        "the gate would scan a different trace than the worker writes"


# 4. a non-RegistryError out of the real dispatch is caught and redacted -----------------------------
def _real_cfg_env(tmp_path, monkeypatch):
    run = tmp_path / "run"
    run.mkdir()
    audit = run / "audit.jsonl"
    cfg = {"run_dir": str(run), "ledger_db": str(run / "ledger.sqlite3"),
           "lane_caps": {"omlx": 1}, "estimates": {"omlx": 0.0}, "budget_cap_usd": 1.0,
           "max_attempts": 1, "dispatch": "real", "key_names": ["N3D_KEY"]}
    (run / "config.json").write_text(json.dumps(cfg))
    monkeypatch.setenv("GATE_CONFIG", str(run / "config.json"))
    monkeypatch.setenv("GATE_AUDIT_LOG", str(audit))
    monkeypatch.setenv("N3D_KEY", SENT)
    return cfg, run


def test_dispatch_exception_is_caught_as_failed_and_redacted(tmp_path, monkeypatch):
    _clean_env(tmp_path, monkeypatch)
    _real_cfg_env(tmp_path, monkeypatch)
    box: list = []
    _stub_subagent(monkeypatch, box)
    mod = _module("gate_dispatch", "exc")
    monkeypatch.chdir(tmp_path)
    disp = mod.RealDispatcher({"run_dir": str(tmp_path / "run")})

    def boom(*a, **k):
        raise RuntimeError(f"upstream said: bad key {SENT}")

    disp.registry.select_provider = boom
    disp.registry.create_agent = boom
    req = {"request_id": "r1", "lane": "omlx"}
    try:
        out = asyncio.run(disp.dispatch(req, 1, {}))
    except Exception as exc:  # noqa: BLE001 - what escapes must not hold the value either
        assert SENT not in f"{exc!r} {exc}"
        pytest.fail("a non-RegistryError escaped the real dispatch instead of a failed outcome")
    assert out["outcome"] == "failed" and out["verified"] is False
    assert SENT not in json.dumps(out)


def test_activity_never_carries_the_value_into_history(tmp_path, monkeypatch):
    _clean_env(tmp_path, monkeypatch)
    cfg, run = _real_cfg_env(tmp_path, monkeypatch)
    sys.path.insert(0, str(SCRIPTS))
    act = _module("gate_activities", "hist")

    class Boom:
        async def dispatch(self, req, attempt, cfg):
            raise RuntimeError(f"upstream said: bad key {SENT}")

    monkeypatch.setattr(act, "real_dispatcher", lambda cfg: Boom())
    monkeypatch.setattr(act.activity, "heartbeat", lambda *a, **k: None)
    req = {"request_id": "r1", "lane": "omlx", "root_id": "root-1", "workflow_id": "w",
           "depth": 3}
    err = None
    result = None
    try:
        result = asyncio.run(act.run_request.__wrapped__(req) if hasattr(
            act.run_request, "__wrapped__") else act.run_request(req))
    except BaseException as exc:  # noqa: BLE001
        err = exc
    seen = [json.dumps(result, default=str)] if result is not None else []
    if err is not None:
        seen += [str(err), repr(err), "".join(__import__("traceback").format_exception(err))]
    assert all(SENT not in s for s in seen), "the key value reached the activity result or error"
    assert err is None, "a dispatch failure escaped as an activity error instead of a failed outcome"


# 5. a leak found and removed inside the run dir is still a failure ------------------------------------
def test_report_fails_when_scrub_removed_a_value(tmp_path, monkeypatch, capsys):
    _, gate = _gate(tmp_path, monkeypatch, "scrubfail")
    trace = gate.run_dir / "fake_trace.jsonl"
    trace.write_text("{}\n")
    rc = gate.report(trace)
    out = capsys.readouterr()
    text = out.out + out.err
    assert SENT not in text and "n3c-sentinel" not in text, "a key value was printed"
    assert gate.audit_log.name in text, "the leaking file is not named"
    assert rc != 0, "a key value was found and removed in the audit log but the run passed"
    assert any("FAIL" in ln and gate.audit_log.name in ln for ln in text.splitlines())


# 6. real mode always pipes the worker through the redactor ---------------------------------------------
class CapShim(ScriptShim):
    def popen(self, argv, *a, **kw):
        if any(str(x).endswith("gate_worker.py") for x in argv):
            self.stdout_arg = kw.get("stdout")
        return super().popen(argv, *a, **kw)


def test_worker_output_piped_even_without_a_key_in_env(tmp_path, monkeypatch):
    setup_env(tmp_path, monkeypatch, {"N3D_KEY": SENT})
    monkeypatch.delenv("N3D_KEY")
    shim = CapShim("print('line-from-worker', flush=True)")
    mod, gate = make_gate(tmp_path, monkeypatch, "real", shim, "pipe")
    try:
        assert gate.secrets == []
        proc = gate.spawn("worker", "gate_worker.py")
        proc.wait(10)
        for t in gate._pumps:
            t.join(5)
        assert shim.stdout_arg == subprocess.PIPE, "the worker writes straight to its log"
        assert b"line-from-worker" in (gate.run_dir / "worker.log").read_bytes()
    finally:
        shim.reap()
