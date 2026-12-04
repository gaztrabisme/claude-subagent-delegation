"""N3 port r2: bar at every entry, scrub never writes outside, least-privilege keys, redaction (SPEC.md)."""

from __future__ import annotations

import asyncio
import contextlib
import io
import json
import os
import signal
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest

from ..n1b._util import ORCH
from ..n1b._util import load as load_script
from ..n3._common import Shim, make_gate, setup_env, worker_env

SCRIPTS = ORCH.parent
REPO = ORCH.parents[2]
MSG = "real mode is barred"
VAL = "n3port-sentinel-4f5a6b7c8d9e"


def _real_cfg(tmp_path: Path, **over) -> dict:
    run_dir = tmp_path / "run"
    run_dir.mkdir(exist_ok=True)
    cfg = {"address": "127.0.0.1:1", "run_dir": str(run_dir), "ledger_db": str(run_dir / "l.sqlite3"),
           "lane_caps": {"omlx": 1}, "estimates": {"omlx": 0.0}, "budget_cap_usd": 0.3, "max_attempts": 1,
           "dispatch": "real", "key_names": [], "config_paths": [], "trace_path": str(run_dir / "t.jsonl")}
    cfg.update(over)
    (run_dir / "config.json").write_text(json.dumps(cfg))
    return cfg


# ---- a. the bar at every entry ------------------------------------------------------------------------------


def test_gate_worker_run_directly_is_barred(tmp_path):
    cfg = _real_cfg(tmp_path)
    audit = tmp_path / "run" / "audit.jsonl"
    env = {"HOME": str(tmp_path), "PATH": os.environ.get("PATH", "/usr/bin:/bin"), "PYTHONUNBUFFERED": "1",
           "GATE_CONFIG": str(tmp_path / "run" / "config.json"), "GATE_AUDIT_LOG": str(audit)}
    proc = subprocess.Popen([sys.executable, str(SCRIPTS / "gate_worker.py")], env=env, cwd=str(REPO),
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                            start_new_session=True)
    try:
        out, err = proc.communicate(timeout=40)
    except subprocess.TimeoutExpired:
        os.killpg(proc.pid, signal.SIGKILL)
        out, err = proc.communicate()
        pytest.fail(f"the worker kept running (no bar): {err[-300:]}")
    assert proc.returncode == 2, (proc.returncode, (out + err)[-400:])
    assert MSG in out + err, (out + err)[-400:]
    assert not audit.exists() or "worker_started" not in audit.read_text()
    assert cfg["dispatch"] == "real"


def test_gate_run_real_refuses_before_any_process(tmp_path, monkeypatch, capsys):
    setup_env(tmp_path, monkeypatch, {"N3P_KEY": VAL})
    shim = Shim()
    mod, gate = make_gate(tmp_path, monkeypatch, "real", shim, "bar")

    def stop(*a, **k):
        raise RuntimeError("test stop")

    monkeypatch.setattr(mod, "wait_for", stop)
    text = ""
    try:
        rc = gate.run()
    except SystemExit as exc:
        rc, text = exc.code, str(exc.code)
    out = capsys.readouterr()
    assert shim.calls == [], f"Gate.run started processes: {[c[0][:3] for c in shim.calls]}"
    assert rc not in (0, None), "Gate.run reported success for real dispatch"
    assert MSG in text + out.out + out.err


def _stub_registry(monkeypatch, created: list, constructed: list):
    from subagent import runs
    from subagent.guard import supervisor

    class Reg:
        def __init__(self, settings):
            constructed.append(1)
            self.settings = settings
            self.trace = None

        def select_provider(self, lane, fb):
            return type("P", (), {"name": lane})()

        def create_agent(self, *a, **k):
            created.append(k)
            raise RuntimeError("create_agent must not be reached")

        def shutdown(self):
            pass

    class Sup:
        def __init__(self, *a, **k):
            pass

        def cleanup(self):
            pass

    monkeypatch.setattr(runs, "Registry", Reg)
    monkeypatch.setattr(supervisor, "Supervisor", Sup)


def _fresh(monkeypatch, tag):
    for name in ("gate_common", "gate_dispatch", "gate_activities", "gate_ledger"):
        monkeypatch.delitem(sys.modules, name, raising=False)
    return load_script(SCRIPTS / "gate_dispatch.py", f"gate_dispatch_n3port_{tag}")


def test_real_dispatcher_dispatch_is_barred(tmp_path, monkeypatch):
    cfg = _real_cfg(tmp_path)
    created: list = []
    _stub_registry(monkeypatch, created, [])
    mod = _fresh(monkeypatch, "disp")
    disp = mod.RealDispatcher(cfg)
    req = {"request_id": "r1", "lane": "omlx", "root_id": "root-1", "workflow_id": "w", "depth": 3}
    text = ""
    try:
        result = asyncio.run(disp.dispatch(req, 1, cfg))
        text = json.dumps(result, default=str)
        assert result.get("outcome") != "completed"
    except BaseException as exc:  # noqa: BLE001 - a raised refusal is fine
        text = f"{exc!r} {exc}"
    assert created == [], "the real dispatcher created an agent"
    assert MSG in text, f"no bar message from RealDispatcher.dispatch: {text[:300]}"


def test_run_request_real_starts_no_attempt_and_builds_no_registry(tmp_path, monkeypatch):
    pytest.importorskip("temporalio")
    cfg = _real_cfg(tmp_path)
    audit = tmp_path / "run" / "audit.jsonl"
    monkeypatch.setenv("GATE_CONFIG", str(tmp_path / "run" / "config.json"))
    monkeypatch.setenv("GATE_AUDIT_LOG", str(audit))
    created, constructed = [], []
    _stub_registry(monkeypatch, created, constructed)
    _fresh(monkeypatch, "act")
    act = load_script(SCRIPTS / "gate_activities.py", "gate_activities_n3port")
    monkeypatch.setattr(act.activity, "heartbeat", lambda *a, **k: None)
    req = {"request_id": "r1", "lane": "omlx", "root_id": "root-1", "workflow_id": "w", "depth": 3}
    fn = getattr(act.run_request, "__wrapped__", act.run_request)
    with contextlib.suppress(BaseException):  # a raised or a failed refusal are both fine
        asyncio.run(fn(req))
    text = audit.read_text() if audit.exists() else ""
    assert "child_start" not in text, "an attempt was started for a barred real request"
    assert constructed == [] and created == [], "a Registry was built or used for a barred real request"
    assert cfg["dispatch"] == "real"


# ---- b. scrub_file never writes outside the run dir -------------------------------------------------------------


def _scrub_gate(tmp_path, monkeypatch, tag):
    setup_env(tmp_path, monkeypatch, {"N3P_KEY": VAL})
    mod, gate = make_gate(tmp_path, monkeypatch, "real", Shim(), tag)
    gate.secrets = [VAL]
    return gate


def _snapshot(directory: Path) -> dict:
    return {p.name: (p.is_symlink(), os.readlink(p) if p.is_symlink() else p.read_bytes())
            for p in sorted(directory.iterdir())}


def _handled(gate, inside: Path, returned: bool) -> bool:
    return returned is True or VAL.encode() not in inside.read_bytes()


def test_outside_symlink_to_an_inside_file_is_refused(tmp_path, monkeypatch):
    gate = _scrub_gate(tmp_path, monkeypatch, "s1")
    inside = gate.run_dir / "target.jsonl"
    inside.write_text(f'{{"v":"{VAL}"}}\n')
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "link.jsonl").symlink_to(inside)
    before = _snapshot(outside)
    returned = gate.scrub_file(outside / "link.jsonl")
    assert _snapshot(outside) == before, "the scrub created, replaced or removed something outside the run dir"
    assert (outside / "link.jsonl").is_symlink()
    assert _handled(gate, inside, returned), "the secret is still in the inside file and was not reported"


def test_symlinked_parent_inside_the_run_dir_is_refused(tmp_path, monkeypatch):
    gate = _scrub_gate(tmp_path, monkeypatch, "s2")
    real = gate.run_dir / "real.jsonl"
    real.write_text(f'{{"v":"{VAL}"}}\n')
    outside = tmp_path / "outside2"
    outside.mkdir()
    (outside / "f.jsonl").symlink_to(real)
    (gate.run_dir / "sub").symlink_to(outside)
    before = _snapshot(outside)
    returned = gate.scrub_file(gate.run_dir / "sub" / "f.jsonl")
    assert _snapshot(outside) == before, "the scrub wrote through a symlinked parent directory"
    assert (outside / "f.jsonl").is_symlink()
    assert _handled(gate, real, returned), "the secret is still in the inside file and was not reported"


def test_inside_symlink_is_not_replaced_and_its_target_is_not_left_unreported(tmp_path, monkeypatch):
    gate = _scrub_gate(tmp_path, monkeypatch, "s3")
    real = gate.run_dir / "real2.jsonl"
    real.write_text(f'{{"v":"{VAL}"}}\n')
    link = gate.run_dir / "link2.jsonl"
    link.symlink_to(real)
    returned = gate.scrub_file(link)
    assert link.is_symlink(), "the symlink itself was replaced by a regular file"
    assert _handled(gate, real, returned), "the secret is still in the target and was not reported"


# ---- c. least privilege for keys ----------------------------------------------------------------------------------


def _lane_config(tmp_path: Path, extra: dict[str, str], lane_env: dict[str, str]) -> Path:
    parts = ['[core]\ndefault_provider = "omlx"\n']
    for name, env in {**lane_env, **extra}.items():
        parts.append(f'\n[providers.{name}]\ndriver = "claude"\nbase_url = "http://127.0.0.1:1"\n'
                     f'model = "m"\napi_key_env = "{env}"\n')
    path = tmp_path / "lanes.toml"
    path.write_text("".join(parts))
    return path


def _worker_environment(tmp_path, monkeypatch, cfg_path, env: dict[str, str], tag):
    home = tmp_path / "home"
    home.mkdir(exist_ok=True)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("SUBAGENT_CONFIG", str(cfg_path))
    monkeypatch.setenv("GATE_AUDIT_LOG", "restore-me")
    monkeypatch.delenv("GATE_CONFIG", raising=False)
    for k, v in env.items():
        monkeypatch.setenv(k, v)
    shim = Shim()
    _mod, gate = make_gate(tmp_path, monkeypatch, "real", shim, tag)
    gate.spawn("worker", "gate_worker.py")
    return worker_env(shim)


def test_only_lane_providers_get_their_key_forwarded(tmp_path, monkeypatch):
    cfg = _lane_config(tmp_path, {"other": "N3P_OTHER_KEY"},
                       {"omlx": "N3P_OMLX_KEY", "deepseek": "N3P_DEEPSEEK_KEY"})
    env = _worker_environment(tmp_path, monkeypatch, cfg, {
        "N3P_OMLX_KEY": "n3port-omlx-value-1a2b3c", "N3P_DEEPSEEK_KEY": "n3port-ds-value-4d5e6f",
        "N3P_OTHER_KEY": "n3port-other-value-7a8b9c"}, "c1")
    assert env.get("N3P_OMLX_KEY") and env.get("N3P_DEEPSEEK_KEY"), "a lane provider's key is not forwarded"
    assert "N3P_OTHER_KEY" not in env, "a provider outside lane_caps had its key forwarded to the worker"


@pytest.mark.parametrize("name", ["LC_PROVIDER_AUTH", "PYTHONPATH", "PYTHONSTARTUP", "HTTPS_PROXY", "ALL_PROXY"])
def test_reserved_api_key_env_names_are_refused_or_not_forwarded(tmp_path, monkeypatch, name):
    cfg = _lane_config(tmp_path, {}, {"omlx": name})
    value = str(tmp_path / "n3port-reserved-value")
    try:
        env = _worker_environment(tmp_path, monkeypatch, cfg, {name: value}, "c2")
    except SystemExit:
        return  # refused before any child started
    assert name not in env, f"{name} (declared as an api_key_env) reached the worker"


def test_parent_runtime_and_proxy_variables_are_not_passed(tmp_path, monkeypatch):
    cfg = _lane_config(tmp_path, {}, {"omlx": "N3P_OMLX_KEY"})
    env = _worker_environment(tmp_path, monkeypatch, cfg, {
        "N3P_OMLX_KEY": "n3port-omlx-value-9z8y7x", "LC_ALL": "C", "LC_N3P": "x",
        "PYTHONPATH": str(tmp_path), "PYTHONHOME": str(tmp_path), "HTTPS_PROXY": "http://127.0.0.1:9",
        "HTTP_PROXY": "http://127.0.0.1:9", "NO_PROXY": "*"}, "c3")
    bad = [n for n in env if n.startswith(("LC_", "PYTHON")) and n != "PYTHONUNBUFFERED"
           or n.upper() in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "NO_PROXY")]
    assert bad == [], f"runtime or proxy variables reached the worker: {bad}"


def test_health_resolve_cmd_child_sees_no_provider_key(tmp_path):
    cmd = "import os\nfor k in os.environ: print('http://h/' + k)\n"
    toml = tmp_path / "h.toml"
    toml.write_text(textwrap.dedent(f'''
        [core]
        default_provider = "x"
        [providers.x]
        driver = "claude"
        model = "m"
        api_key_env = "N3P_HEALTH_KEY"
        [providers.x.health]
        kind = "llamacpp"
        resolve_cmd = [{json.dumps(sys.executable)}, "-c", {json.dumps(cmd)}]
    '''))
    probe = ("import json, sys\nfrom pathlib import Path\nfrom subagent import config, health\n"
             "s = config.load_paths([Path(sys.argv[1])])\n"
             "print(json.dumps(health.resolve_urls(s.providers['x'])))\n")
    env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "HOME": str(tmp_path),
           "N3P_HEALTH_KEY": "n3port-health-value-5f6a7b", "N3P_OTHER_SECRET": "n3port-other-secret-8c9d0e"}
    out = subprocess.run([sys.executable, "-c", probe, str(toml)], env=env, cwd=str(REPO),
                         capture_output=True, text=True, timeout=60)
    assert out.returncode == 0, out.stderr[-400:]
    urls = json.loads(out.stdout.splitlines()[-1])
    assert any(u.endswith("/PATH") for u in urls), f"the resolve child printed no environment: {urls}"
    assert not [u for u in urls if u.endswith(("N3P_HEALTH_KEY", "N3P_OTHER_SECRET"))], \
        "the health resolve_cmd child inherited a key from the worker environment"


# ---- d. redaction ----------------------------------------------------------------------------------------------------


def test_literal_api_key_never_reaches_the_trace(tmp_path, monkeypatch):
    from subagent.runs import Registry
    from tests.conftest import make_settings
    from tests.test_lane_status import _fake_claude_provider

    lit = "n3port-literal-key-7c1d9e2f"
    monkeypatch.setenv("HOME", str(tmp_path))
    prov = _fake_claude_provider(model="m-" + lit, api_key=lit)  # the fake CLI echoes its model on failure
    prov.pop("api_key_env")
    trace = tmp_path / "trace.jsonl"
    settings = make_settings(tmp_path, providers={"glm": prov}, trace=str(trace))
    ws = tmp_path / "ws"
    ws.mkdir()
    reg = Registry(settings, start_reaper=False)
    try:
        agent = reg.create_agent("a", ws, provider="glm", fallback="none")
        assert agent.wait_ready(30) is None
        run = agent.delegate("do it", "true", timeout=30, max_steps=3)
        run.done.wait(60)
    finally:
        reg.shutdown()
    assert trace.exists()
    assert lit not in trace.read_text(), "a literal api_key reached the shared trace"


def test_report_removes_or_reports_a_key_in_worker_log(tmp_path, monkeypatch, capsys):
    gate = _scrub_gate(tmp_path, monkeypatch, "d2")
    gate.audit_log.write_text('{"type":"x"}\n')
    log = gate.run_dir / "worker.log"
    log.write_text(f"auth failed for {VAL}\n")
    trace = gate.run_dir / "fake_trace.jsonl"
    trace.write_text("{}\n")
    rc = gate.report(trace)
    out = capsys.readouterr()
    text = out.out + out.err
    assert VAL not in text
    assert VAL.encode() not in log.read_bytes() or (rc != 0 and "worker.log" in text), \
        "the key value is still in worker.log and report() did not fail on it"


def test_orchestrator_process_has_gate_config_so_its_audit_redacts(tmp_path, monkeypatch):
    setup_env(tmp_path, monkeypatch, {"N3P_KEY": VAL})
    monkeypatch.delenv("GATE_CONFIG", raising=False)
    mod, gate = make_gate(tmp_path, monkeypatch, "real", Shim(), "d3")
    (gate.run_dir / "config.json").write_text(json.dumps(gate.cfg))
    # TCR-N3f-3: a Gate no longer writes the parent's GATE_CONFIG; its children get it through Gate.env, and the
    # orchestrator's own audit() redacts through the registry (asserted below, unchanged).
    assert "GATE_CONFIG" not in os.environ, "the Gate changed the parent's GATE_CONFIG"
    assert gate.env["GATE_CONFIG"] == str(gate.run_dir / "config.json"), "the children lost their GATE_CONFIG"
    monkeypatch.setenv("N3P_KEY", VAL)
    mod.audit("note", detail=f"provider said {VAL}")
    assert VAL.encode() not in gate.audit_log.read_bytes()


def _common(monkeypatch, tag):
    for name in ("gate_common",):
        monkeypatch.delitem(sys.modules, name, raising=False)
    return load_script(SCRIPTS / "gate_common.py", f"gate_common_n3port_{tag}")


def test_failure_to_read_config_literals_fails_closed_and_is_not_cached(tmp_path, monkeypatch):
    lit = "n3port-literal-9e8d7c6b5a"
    bad = tmp_path / "bad.toml"
    bad.write_text("this is = = not toml [[[\n")
    cfg = _real_cfg(tmp_path, config_paths=[str(bad)])
    audit_log = tmp_path / "run" / "audit.jsonl"
    monkeypatch.setenv("GATE_CONFIG", str(tmp_path / "run" / "config.json"))
    monkeypatch.setenv("GATE_AUDIT_LOG", str(audit_log))
    common = _common(monkeypatch, "lit")
    with pytest.raises(BaseException):  # noqa: B017, PT011 - any refusal is fine
        common.audit("note", detail=f"x {lit} y")
    assert not audit_log.exists() or lit not in audit_log.read_text(), "an unredacted record was written"
    # the file is repaired; the failure must not have been cached (same GATE_CONFIG stamp)
    bad.write_text(f'[core]\ndefault_provider = "p0"\n[providers.p0]\ndriver = "claude"\n'
                   f'base_url = "http://127.0.0.1:1"\nmodel = "m"\napi_key = "{lit}"\n')
    assert lit not in json.dumps(common.redact_obj({"d": f"x {lit} y"})), "the failure was cached as no literals"
    assert cfg["dispatch"] == "real"


def test_unreadable_gate_config_fails_closed(tmp_path, monkeypatch):
    audit_log = tmp_path / "audit.jsonl"
    monkeypatch.setenv("GATE_CONFIG", str(tmp_path / "does-not-exist.json"))
    monkeypatch.setenv("GATE_AUDIT_LOG", str(audit_log))
    monkeypatch.setenv("N3P_K", VAL)
    common = _common(monkeypatch, "unread")
    with contextlib.suppress(BaseException):
        common.audit("note", detail=f"x {VAL} y")
    assert not audit_log.exists() or VAL not in audit_log.read_text(), \
        "audit() wrote an unredacted record although GATE_CONFIG was unreadable"


@pytest.mark.parametrize("secret", ["n3port-nl-secret-5d6e7f\n", "n3port-ml-part1-a1b2c3\nn3port-ml-part2-d4e5f6"])
def test_trailing_newline_and_multiline_secrets_are_redacted(tmp_path, monkeypatch, secret):
    setup_env(tmp_path, monkeypatch, {"N3P_KEY": secret})
    mod, gate = make_gate(tmp_path, monkeypatch, "real", Shim(), "d5")
    parts = [p for p in secret.splitlines() if p.strip()]
    lines = b"".join(f"auth failed: {p} (401)\n".encode() for p in parts)
    gate._pump(io.BytesIO(lines), "worker.log")
    data = (gate.run_dir / "worker.log").read_bytes()
    for part in parts:
        assert part.encode() not in data, "a key (line) reached worker.log"
    (gate.run_dir / "config.json").write_text(json.dumps(gate.cfg))
    monkeypatch.setenv("GATE_CONFIG", str(gate.run_dir / "config.json"))
    monkeypatch.setenv("N3P_KEY", secret)
    common = _common(monkeypatch, "nl")
    redacted = json.dumps(common.redact_obj({"d": "got " + " | ".join(parts)}))
    assert not [p for p in parts if p in redacted], "redact_obj left a key (line) in place"
