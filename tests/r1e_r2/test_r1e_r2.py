"""R1e r2: hook drivers refuse off macOS before any state is written (see SPEC.md)."""

from __future__ import annotations

import sys
import uuid
from pathlib import Path

import pytest

from subagent import egress, runs
from subagent.providers import claude as claude_driver
from subagent.providers.base import Session
from subagent.runs import Registry, RegistryError
from tests.conftest import make_settings

HOOK = ["claude", "codex", "dsh"]
OFF = ["linux", "win32"]


def _bin(tmp_path: Path, name: str) -> Path:
    d = tmp_path / "bin"
    d.mkdir(exist_ok=True)
    p = d / name
    p.write_text(f"#!{sys.executable}\nimport sys\nsys.exit(0)\n", encoding="utf-8")
    p.chmod(0o755)
    return p


def _settings(tmp_path: Path, monkeypatch):
    codex_home = tmp_path / "codex_home"
    codex_home.mkdir(exist_ok=True)
    (codex_home / "auth.json").write_text("{}", encoding="utf-8")
    monkeypatch.setenv("CODEX_HOME", str(codex_home))
    monkeypatch.setenv("DEEPSEEK_API_KEY", "k")
    monkeypatch.setenv("XAI_API_KEY", "k")
    providers = {
        "claude": {"driver": "claude", "vendor": "zai", "base_url": "http://127.0.0.1:1", "api_key": "k",
                   "binary": str(_bin(tmp_path, "claude")), "max_agents": 1},
        "codex": {"driver": "codex", "vendor": "codex", "binary": str(_bin(tmp_path, "codex")),
                  "max_agents": 1},
        "dsh": {"driver": "dsh", "vendor": "deepseek", "binary": str(_bin(tmp_path, "dsh")),
                "api_key_env": "DEEPSEEK_API_KEY", "experimental": True, "max_agents": 1},
        "grok": {"driver": "grok", "vendor": "xai", "binary": str(_bin(tmp_path, "grok")),
                 "api_key_env": "XAI_API_KEY", "max_agents": 1},
        "antigravity": {"driver": "antigravity", "vendor": "gemini",
                        "binary": str(_bin(tmp_path, "agy")), "max_agents": 1},
    }
    ws = tmp_path / "ws"
    ws.mkdir(exist_ok=True)
    return make_settings(tmp_path, providers=providers), ws


@pytest.fixture
def rig(tmp_path, monkeypatch):
    settings, ws = _settings(tmp_path, monkeypatch)
    proxies: list[str] = []
    real_start = egress.EgressProxy.start

    def spy(self):
        proxies.append("start")
        return real_start(self)

    monkeypatch.setattr(egress.EgressProxy, "start", spy)
    reg = Registry(settings, start_reaper=False)
    yield settings, ws, reg, proxies
    reg.shutdown()


def _files(settings) -> list[str]:
    root = Path(settings.session_root)
    return sorted(str(p.relative_to(root)) for p in root.rglob("*")) if root.exists() else []


def _no_state(settings):
    names = _files(settings)
    assert not any(n.startswith("agents") for n in names), names
    assert not any(n.endswith(("approval.key", "claude-home")) for n in names), names


# ---- 1. create_agent ---------------------------------------------------------------------------------------


@pytest.mark.parametrize("plat", OFF)
@pytest.mark.parametrize("driver", HOOK)
def test_create_agent_refuses_and_writes_nothing(rig, monkeypatch, plat, driver):
    settings, ws, reg, proxies = rig
    monkeypatch.setattr(sys, "platform", plat)
    with pytest.raises(RegistryError, match="RR-17"):
        reg.create_agent("a", ws, provider=driver, agent_id="a1")
    _no_state(settings)
    assert proxies == []


@pytest.mark.parametrize("plat", OFF)
@pytest.mark.parametrize("driver", HOOK)
def test_create_agent_does_not_evict_an_idle_agent_to_make_room(rig, monkeypatch, plat, driver):
    settings, ws, reg, _ = rig
    monkeypatch.setattr(sys, "platform", "darwin")
    idle = reg.create_agent("idle", ws, provider=driver, agent_id="idle1")
    idle.wait_ready(10)
    calls: list[str] = []
    monkeypatch.setattr(runs.Agent, "try_release", lambda self: calls.append("try_release") or True)
    real_close = runs.Agent.close
    monkeypatch.setattr(runs.Agent, "close",
                        lambda self, *a, **k: calls.append("close") or real_close(self, *a, **k))
    monkeypatch.setattr(Registry, "_releasable", staticmethod(lambda agents, grace: agents[0] if agents else None))
    monkeypatch.setattr(sys, "platform", plat)
    before = _files(settings)
    with pytest.raises(RegistryError, match="RR-17"):
        reg.create_agent("new", ws, provider=driver, agent_id="new1")
    assert calls == [], f"an idle agent was released to make room: {calls}"
    assert not idle.closed
    assert _files(settings) == before


# ---- 2. adopt ----------------------------------------------------------------------------------------------


def _record(settings, driver: str, agent_id: str) -> dict:
    root = Path(settings.session_root) / "agents" / agent_id
    home = {"claude": str(root / "claude-home"), "codex": str(root / "codex-home")}.get(driver)
    return {"provider": driver, "agent_id": agent_id, "agent_home": home, "session_id": "s1"}


@pytest.mark.parametrize("plat", OFF)
@pytest.mark.parametrize("driver", HOOK)
def test_adopt_refuses_and_writes_nothing(rig, monkeypatch, plat, driver):
    settings, ws, reg, proxies = rig
    monkeypatch.setattr(sys, "platform", plat)
    agent_id = f"loop-{uuid.uuid4()}"
    with pytest.raises(RegistryError, match="RR-17"):
        reg.adopt(_record(settings, driver, agent_id), workspace=ws)
    _no_state(settings)
    assert proxies == []


# ---- 3. provider selection and fallback ----------------------------------------------------------------------


@pytest.mark.parametrize("plat", OFF)
@pytest.mark.parametrize("driver", HOOK)
def test_selection_reports_the_provider_unavailable_with_the_reason(rig, monkeypatch, plat, driver):
    settings, _ws, reg, _ = rig
    monkeypatch.setattr(sys, "platform", plat)
    cfg = settings.providers[driver]
    assert "RR-17" in (cfg.unavailable() or "")
    assert cfg.as_dict()["available"] is False
    with pytest.raises(RegistryError, match="RR-17"):
        reg.select_provider(driver, "full")


@pytest.mark.parametrize("plat", OFF)
@pytest.mark.parametrize("driver", HOOK)
def test_route_skips_a_hook_driver_before_any_work(rig, monkeypatch, plat, driver):
    settings, ws, reg, proxies = rig
    monkeypatch.setattr(sys, "platform", "darwin")
    agent = reg.create_agent("a", ws, provider=driver, agent_id="r1")
    agent.wait_ready(10)
    spawned: list[str] = []
    monkeypatch.setattr("subagent.providers.base.Process._start",
                        lambda self, **k: spawned.append("start") or (_ for _ in ()).throw(RuntimeError("spawned")))
    monkeypatch.setattr(sys, "platform", plat)
    run = agent.submit("task", verification="true")
    run.done.wait(timeout=20)
    message = f"{run.error or ''} {run.error_detail or ''}"
    assert "RR-17" in message, message
    assert spawned == []
    assert proxies == [], "an egress proxy was started for a refused hook-driver agent"


# ---- 4. ClaudeProvider.boot -----------------------------------------------------------------------------------


@pytest.mark.parametrize("plat", OFF)
def test_claude_boot_refuses_before_creating_its_home(rig, monkeypatch, plat):
    settings, _ws, _reg, _ = rig
    monkeypatch.setattr(sys, "platform", plat)
    called: list[str] = []
    real = type(settings).agent_home
    monkeypatch.setattr(type(settings), "agent_home",
                        lambda self, agent_id: called.append(agent_id) or real(self, agent_id))
    try:
        err, _ = claude_driver.CLAUDE_PROVIDER.boot(settings, "b1", settings.providers["claude"])
    except RuntimeError as exc:
        err = str(exc)
    assert err and "RR-17" in err
    assert called == [], "agent_home (which creates claude-home) ran before the refusal"
    assert not any("claude-home" in n for n in _files(settings))


# ---- 5. no proxy for a refused agent (also covered in 1, 2 and 3) ------------------------------------------------


# ---- 6. regression: darwin works; antigravity and grok are unaffected --------------------------------------------


@pytest.mark.parametrize("driver", HOOK)
def test_darwin_create_agent_and_adopt_still_work(rig, monkeypatch, driver):
    settings, ws, reg, _ = rig
    monkeypatch.setattr(sys, "platform", "darwin")
    agent = reg.create_agent("a", ws, provider=driver, agent_id="d1")
    assert agent.wait_ready(10) is None
    assert (Path(settings.session_root) / "agents" / "d1" / "approval.key").exists()
    agent_id = f"loop-{uuid.uuid4()}"
    if driver == "claude":
        settings.agent_home(agent_id)  # the record's home exists, as the loop leaves it
    adopted = reg.adopt(_record(settings, driver, agent_id), workspace=ws)
    assert adopted.agent_id == agent_id


@pytest.mark.parametrize("plat", OFF)
@pytest.mark.parametrize("driver", ["grok", "antigravity"])
def test_non_hook_drivers_are_unaffected_off_darwin(rig, monkeypatch, plat, driver):
    settings, ws, reg, _ = rig
    monkeypatch.setattr(sys, "platform", plat)
    assert settings.providers[driver].unavailable() is None
    assert settings.providers[driver].as_dict()["available"] is True
    agent = reg.create_agent("a", ws, provider=driver, agent_id="n1")
    assert agent.agent_id == "n1"
    assert Session  # imported for type parity with other r1e tests
