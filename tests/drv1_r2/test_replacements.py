"""DRV-1 r2: replacement coverage for kept code whose only test was driver-specific.

These pass on the pre-DRV-1 tree and after DRV-1: they use the real Registry,
the NativeProvider double from tests/test_provider_hooks.py, and a direct Run.
"""

from __future__ import annotations

import asyncio
import importlib
import threading
from collections import deque

import pytest

from subagent import providers
from subagent.config import APPROVAL_HOOK
from subagent.guard.classify import classify
from subagent.runs import FAILED, WORKING, Registry, RegistryError, Run
from subagent.telemetry.trace import Trace
from tests.conftest import make_settings
from tests.test_provider_hooks import NativeProvider, outcome
from tests.test_runs import _wait


@pytest.fixture
def native(tmp_path, monkeypatch):
    driver = NativeProvider()
    monkeypatch.setattr(providers, "for_driver", lambda _: driver)
    settings = make_settings(
        tmp_path, run_timeout=30, rate_limit_backoff=0.001, rate_limit_retries=1
    )
    registry = Registry(settings, start_reaper=False, trace=Trace(tmp_path / "trace.jsonl"))
    monkeypatch.setenv("SUBAGENT_CONFIG", str(tmp_path / "subagent.toml"))
    try:
        server = importlib.import_module("subagent.mcp_server")
    except ImportError:
        server = None
    if server is not None:
        monkeypatch.setattr(server, "registry", registry)
        monkeypatch.setattr(server, "settings", settings)
    yield driver, registry, server
    registry.shutdown()


def test_registry_protects_the_approval_hook_and_session_guard_files(tmp_path):
    """Finding 1: Registry.__init__'s protect() calls, over kept providers."""
    settings = make_settings(tmp_path, supervisor="allow-escalations")
    registry = Registry(settings, start_reaper=False)
    try:
        targets = [
            APPROVAL_HOOK,
            settings.session_root / "agents" / "guard-agent" / "approval.key",
            settings.session_root / "agents" / "guard-agent" / "settings.json",
        ]
        for target in targets:
            verdict = classify("Write", {"file_path": str(target)}, tmp_path)
            assert verdict.action == "deny", (target, verdict.action, verdict.reason)
            assert "server" in verdict.reason.lower() or "guard" in verdict.reason.lower(), (
                target, verdict.reason
            )
    finally:
        registry.shutdown()


def test_continue_after_a_never_admitted_native_run_refuses(native, tmp_path):
    """Finding 4a: Agent.follow_up's never-admitted guard."""
    driver, registry, _ = native
    agent = registry.create_agent("never-admitted", tmp_path, "model", fallback="none")
    assert agent.wait_ready(5) is None

    def refuse(*_args, **_kwargs):
        raise RuntimeError("service refused before admission")

    driver.spawn = refuse
    first = agent.delegate("do work", "true")
    _wait(first)
    assert first.state == FAILED
    assert agent.session_id is None
    with pytest.raises(RegistryError, match="never admitted"):
        agent.follow_up("try another turn", "true")


def test_queued_continue_cannot_spawn_after_predecessor_never_admits(native, tmp_path):
    """Finding 4b: _execute's queued-continue guard for a never-admitted native run."""
    driver, registry, _ = native
    entered, release = threading.Event(), threading.Event()

    def refuse(*_args, **_kwargs):
        entered.set()
        assert release.wait(5)
        raise RuntimeError("service refused before admission")

    driver.spawn = refuse
    agent = registry.create_agent("queued-never-admitted", tmp_path, "model", fallback="none")
    assert agent.wait_ready(5) is None
    first = agent.delegate("do work", "true")
    assert entered.wait(5)
    second = agent.follow_up("queued turn", "true")
    release.set()
    _wait(first)
    _wait(second)
    assert second.state == FAILED
    assert second.error and "never admitted" in second.error
    # The queued turn must not have turned into a fresh native delegate.
    assert driver.contexts == []
    assert first.session_id is None


def test_native_human_wait_pauses_the_run_deadline():
    """Finding 5: Run.observe_native_wait / timeout_expired (no driver needed)."""
    run = Run("run-1", "agent-1", "prompt", verification="true")
    run.deadline = 100.0

    run.observe_native_wait({"state": WORKING, "needs_human": True}, 10.0)
    assert run.timeout_expired(10_000.0) is False

    run.observe_native_wait({"state": WORKING, "needs_human": False}, 25.0)
    assert run.deadline == 115.0
    assert run.timeout_expired(114.0) is False
    assert run.timeout_expired(116.0) is True


def test_local_transcript_limit_raw_and_after_archive(native, tmp_path):
    """Finding 7: mcp_server local transcript with limit/raw, live and archived."""
    driver, registry, server = native
    if server is None:
        pytest.skip("mcp >= 2.0.0 (MCPServer) is not installed in this interpreter")
    mcp_package = pytest.importorskip("mcp.server")
    if not hasattr(mcp_package, "MCPServer"):
        pytest.skip("mcp >= 2.0.0 (MCPServer) is not installed in this interpreter")

    driver.results = deque([outcome(result="full service answer")])
    agent = registry.create_agent("transcript", tmp_path, "model", fallback="none")
    assert agent.wait_ready(5) is None
    run = agent.delegate("do work", "true")
    _wait(run)
    run.transcript.extend(["first line", "second line", "last line"])

    live = asyncio.run(server.transcript(run.run_id, limit=1, raw=True))
    assert live["activity"] == ["last line"]
    assert live["showing"] == 1
    assert live["truncated"] is True
    assert live["raw_response"] == "full service answer"

    agent.close("done")
    registry.reap_once()
    assert registry.find_agent(agent.agent_id) is None

    archived = asyncio.run(server.transcript(run.run_id, limit=1, raw=True))
    assert archived["run_id"] == run.run_id
    assert archived["activity"] == ["last line"]
    assert archived["raw_response"] == "full service answer"
