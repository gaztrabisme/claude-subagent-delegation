"""CG-1 r2: adopt, Agent._spawn and the loop --continue path refuse codex and grok. Spec: SPEC.md. Offline."""
from __future__ import annotations

import sys
import uuid
from pathlib import Path
from types import SimpleNamespace

import pytest

from subagent import runs
from subagent.loop.loop import Worker
from subagent.providers import base
from subagent.runs import FAILED, Registry, RegistryError

from ..conftest import make_settings

pytestmark = pytest.mark.uncontained_refusal

CONTAINER = "container lane"
REFUSED = ("codex", "grok")
OPEN = ("claude", "dsh", "antigravity")
PRODUCTION = frozenset({"codex", "grok"})


def _bin(tmp_path: Path, name: str) -> str:
    d = tmp_path / "bin"
    d.mkdir(exist_ok=True)
    p = d / name
    p.write_text(f"#!{sys.executable}\nimport sys\nsys.exit(0)\n", encoding="utf-8")
    p.chmod(0o755)
    return str(p)


@pytest.fixture
def rig(tmp_path, monkeypatch):
    monkeypatch.setattr(sys, "platform", "darwin")
    codex_home = tmp_path / "codex_home"
    codex_home.mkdir()
    (codex_home / "auth.json").write_text("{}", encoding="utf-8")
    monkeypatch.setenv("CODEX_HOME", str(codex_home))
    monkeypatch.setenv("DEEPSEEK_API_KEY", "k")
    monkeypatch.setenv("XAI_API_KEY", "k")
    providers = {
        "claude": {"driver": "claude", "vendor": "zai", "base_url": "http://127.0.0.1:1", "api_key": "k",
                   "binary": _bin(tmp_path, "claude")},
        "codex": {"driver": "codex", "vendor": "codex", "binary": _bin(tmp_path, "codex")},
        "dsh": {"driver": "dsh", "vendor": "deepseek", "binary": _bin(tmp_path, "dsh"),
                "api_key_env": "DEEPSEEK_API_KEY", "experimental": True},
        "grok": {"driver": "grok", "vendor": "xai", "binary": _bin(tmp_path, "grok"),
                 "api_key_env": "XAI_API_KEY"},
        "antigravity": {"driver": "antigravity", "vendor": "gemini", "binary": _bin(tmp_path, "agy")},
    }
    ws = tmp_path / "ws"
    ws.mkdir()
    settings = make_settings(tmp_path, providers=providers)
    reg = Registry(settings, start_reaper=False)
    spy = SimpleNamespace(started=[])

    def start(self, *a, **k):
        spy.started.append("Process._start")
        raise AssertionError("a child process was started")

    monkeypatch.setattr(base.Process, "_start", start)
    yield SimpleNamespace(settings=settings, ws=ws, reg=reg, spy=spy, mp=monkeypatch)
    reg.shutdown()


def _record(settings, driver: str) -> dict:
    agent_id = f"loop-{uuid.uuid4()}"
    root = Path(settings.session_root) / "agents" / agent_id
    if driver == "claude":
        home = str(settings.agent_home(agent_id))  # agent_home creates the directory: claude only
    elif driver == "codex":
        home = str(root / "codex-home")
    else:
        home = None
    return {"provider": driver, "agent_id": agent_id, "agent_home": home, "session_id": "s1"}


def _agent_dirs(settings) -> list[str]:
    root = Path(settings.session_root) / "agents"
    return sorted(p.name for p in root.iterdir()) if root.exists() else []


def _adopt_unrefused(rig, driver):
    """Adopt a record with the refusal switched off, to get a codex/grok Agent a non-routed path could hold."""
    record = _record(rig.settings, driver)
    rig.mp.setattr(base, "UNCONTAINED_REFUSED", frozenset())
    agent = rig.reg.adopt(record, workspace=rig.ws)
    rig.mp.setattr(base, "UNCONTAINED_REFUSED", PRODUCTION)
    return record, agent


# ---- (a) Registry.adopt -----------------------------------------------------------------------------------------------


@pytest.mark.parametrize("driver", REFUSED)
def test_adopt_refuses_a_codex_or_grok_record(rig, driver):
    record = _record(rig.settings, driver)
    with pytest.raises(RegistryError) as err:
        rig.reg.adopt(record, workspace=rig.ws)
    assert CONTAINER in str(err.value) and driver in str(err.value), str(err.value)


@pytest.mark.parametrize("driver", REFUSED)
def test_a_refused_adopt_registers_nothing_and_writes_no_state(rig, driver):
    before = _agent_dirs(rig.settings)
    record = _record(rig.settings, driver)
    with pytest.raises(RegistryError):
        rig.reg.adopt(record, workspace=rig.ws)
    assert rig.reg.agents() == []
    assert _agent_dirs(rig.settings) == before, "adopt wrote an agent directory (approval key) before refusing"


@pytest.mark.parametrize("driver", REFUSED)
def test_adopt_refuses_for_any_fallback_in_the_record(rig, driver):
    for fallback in ("none", "local", "full"):
        record = {**_record(rig.settings, driver), "fallback": fallback}
        with pytest.raises(RegistryError, match="container lane"):
            rig.reg.adopt(record, workspace=rig.ws)
    assert rig.spy.started == []


# ---- (b) Agent._spawn, defence in depth -------------------------------------------------------------------------------


def _fake_run():
    return SimpleNamespace(run_id="r1", request_id=None, verification="true", goal=None, deadline=None)


@pytest.mark.parametrize("driver", REFUSED)
def test_spawn_refuses_before_the_proxy_or_any_driver_spawn(rig, driver):
    _record_, agent = _adopt_unrefused(rig, driver)
    calls: list[str] = []
    rig.mp.setattr(agent.driver, "spawn", lambda *a, **k: calls.append("driver.spawn") or (_ for _ in ()).throw(
        AssertionError("driver.spawn was reached")))
    rig.mp.setattr(type(agent), "_start_egress_proxy", lambda self: calls.append("proxy") or (_ for _ in ()).throw(
        AssertionError("an egress proxy was started")))
    with pytest.raises((RuntimeError, RegistryError)) as err:
        agent._spawn(_fake_run(), "prompt", None)
    assert not isinstance(err.value, AssertionError), err.value
    assert CONTAINER in str(err.value) and driver in str(err.value), str(err.value)
    assert calls == [] and rig.spy.started == []


@pytest.mark.parametrize("driver", REFUSED)
def test_a_non_routed_follow_up_on_an_agent_that_slipped_through_fails_without_spawning(rig, driver):
    _record_, agent = _adopt_unrefused(rig, driver)
    agent.wait_ready(5)
    rig.mp.setattr(agent.driver, "spawn", lambda *a, **k: (_ for _ in ()).throw(AssertionError("driver.spawn")))
    run = agent.follow_up("again", verification="true")
    assert run.done.wait(10), run.state
    assert run.state == FAILED, run.state
    assert CONTAINER in f"{run.error or ''} {run.error_detail or ''}", (run.error, run.error_detail)
    assert rig.spy.started == []


# ---- (c) the loop --continue path -------------------------------------------------------------------------------------


@pytest.mark.parametrize("driver", REFUSED)
def test_loop_continue_refuses_before_any_child(rig, driver):
    server = SimpleNamespace(registry=rig.reg, settings=rig.settings, supervisor=None)
    worker = Worker(server, rig.ws, "true")
    record = {**_record(rig.settings, driver), "model": "m"}
    with pytest.raises(RegistryError, match="container lane"):
        worker.follow_up(record, "fix it")
    assert worker.agent is None and worker.run is None
    assert rig.reg.agents() == []
    assert rig.spy.started == []


# ---- (d) the open drivers are unchanged -------------------------------------------------------------------------------


@pytest.mark.parametrize("driver", OPEN)
def test_adopt_still_works_for_claude_dsh_and_antigravity(rig, driver):
    record = _record(rig.settings, driver)
    agent = rig.reg.adopt(record, workspace=rig.ws)
    assert agent.agent_id == record["agent_id"] and agent.cfg.driver == driver


@pytest.mark.parametrize("driver", OPEN)
def test_spawn_does_not_refuse_claude_dsh_and_antigravity_on_container_grounds(rig, driver):
    record = _record(rig.settings, driver)
    agent = rig.reg.adopt(record, workspace=rig.ws)
    reached: list[str] = []

    class Stop(Exception):
        pass

    rig.mp.setattr(agent.driver, "spawn", lambda *a, **k: reached.append("driver.spawn") or (_ for _ in ()).throw(Stop()))
    rig.mp.setattr(type(agent), "_start_egress_proxy", lambda self: None)
    try:
        agent._spawn(_fake_run(), "prompt", None)
    except Stop:
        pass
    except Exception as exc:  # any other failure must not be the CG-1 refusal
        assert CONTAINER not in str(exc), exc
    assert CONTAINER not in "".join(reached)


def test_the_module_still_reads_the_constant_from_base(rig):
    assert runs.os_boundary_refusal is not None  # the existing RR-17 hook stays in place
    assert base.UNCONTAINED_REFUSED == PRODUCTION
