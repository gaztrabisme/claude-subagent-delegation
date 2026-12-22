"""Exercise MCP policy selection and reconnects with the offline container CLI."""

import asyncio
import dataclasses
import json
import threading
import time
from pathlib import Path

import pytest

from subagent import mcp_server as server
from subagent.loop.loop import Worker
from subagent.runs import Agent, Registry
from subagent.telemetry.trace import Trace
from subagent.vm import AppleContainerBackend

from .conftest import LANE, container_provider, read_trace


@pytest.fixture
def routed(make_lane_settings, tmp_path, worktree, monkeypatch):
    def lane(rate, **kw):
        return container_provider(
            roles=["builder"], pricing={"kind": "per_token", "input": rate, "output": rate},
            **kw,
        )

    settings = make_lane_settings(
        providers={
            LANE: lane(4),
            "unconfigured": lane(1, api_key_env="MISSING_API_KEY_FOR_TEST"),
            "cheaper": lane(2),
        },
        vm={"package_worktrees": [str(worktree)]},
    )
    settings = dataclasses.replace(settings, workspace=worktree)
    reg = Registry.from_settings(
        settings, start_reaper=False, trace=Trace(tmp_path / "trace.jsonl")
    )
    for name in settings.providers:
        reg.lane_status.record_probe(name, True)
    monkeypatch.setattr(server, "registry", reg)
    monkeypatch.setattr(server, "settings", settings)
    try:
        yield reg
    finally:
        reg.shutdown()


def dispatch(**kwargs):
    return asyncio.run(server.delegate(
        "write src/new.py", "test -f src/new.py", wait_seconds=25,
        workspace=str(server.settings.workspace), **kwargs,
    ))


def test_cost_route_real_readiness_and_read_only_reconnect(routed, lane_env, monkeypatch):
    view = asyncio.run(server.list_agents())
    assert all("offline_verify" in p["capabilities"] for p in view["providers"])
    assert all("resume" not in p["capabilities"] for p in view["providers"])
    result = dispatch(role="builder", prefer="cost", require=["offline_verify"])
    assert result["state"] == "completed", result
    assert result["verified"] and not result["resumable"]
    assert result["lane"] == "cheaper" and result["fallback"] == "none"
    selection = result["lane_pick"]
    assert selection["order"] == ["unconfigured", "cheaper", LANE]
    assert "MISSING_API_KEY_FOR_TEST" in selection["skipped"][0]["reason"]
    assert selection["require"] == ["offline_verify"] and selection["prefer"] == "cost"
    with pytest.raises(server.ToolError, match="cannot resume"):
        asyncio.run(server.continue_agent(result["agent_id"], "try again"))
    rid = result["run_id"]
    assert not (server.settings.session_root / "pending" / (rid + ".json")).exists()
    restarted = Registry.from_settings(server.settings, start_reaper=False, trace=routed.trace)
    monkeypatch.setattr(server, "registry", restarted)
    try:
        for source in ("done", "trace"):
            recovered = asyncio.run(server.await_run(rid, 0))
            assert recovered["recovered_from"] == source
            assert recovered["verified"] and not recovered["resumable"]
            assert recovered["state"] == "completed"
            if source == "done":
                Path(result["done_file"]).unlink()
        assert not restarted.agents()
        assert len(lane_env.worker_runs()) == 1
    finally:
        restarted.shutdown()


@pytest.mark.parametrize("options,reason", [
    ({"require": ["resume"]}, "missing capabilities"),
    ({"provider": LANE, "require": ["resume"]}, "lacks"),
    ({"provider": LANE, "prefer": "cost"}, "named provider"),
    ({"prefer": "latency"}, "prefer"),
    ({"prefer": "cost", "fallback": "full"}, "pinned"),
])
def test_incompatible_request_no_execution(routed, lane_env, options, reason):
    rejected = dispatch(**options)
    assert rejected["state"] == "rejected" and reason in rejected["error"]
    assert not lane_env.worker_runs() and not routed.agents()


def test_cannot_fallback_after_container_dispatch(routed, lane_env, monkeypatch):
    original = AppleContainerBackend.run

    def fail_after_dispatch(self, *args, **kwargs):
        original(self, *args, **kwargs)
        raise RuntimeError("lost worker response")

    monkeypatch.setattr(AppleContainerBackend, "run", fail_after_dispatch)
    result = dispatch(require=["max_steps"])
    assert result["state"] == "failed" and result["lane"] == LANE, result
    run = routed.find_run(result["run_id"])
    assert run.worked and not Worker._fallback_ok(run)
    assert len(lane_env.worker_runs()) == 1
    assert not result["verified"]


def test_mcp_cancel_waits_for_slow_cleanup(routed, lane_env, monkeypatch):
    # Reproduce cancellation during setup and a client exiting as soon as cancel returns.
    original = AppleContainerBackend.destroy
    starting = threading.Event()
    cancelled = threading.Event()
    complete = threading.Event()
    monkeypatch.setattr(Agent, "CLOSE_GRACE", 0.01)
    monkeypatch.setattr(Agent, "CLOSE_DRAIN", 0.02)
    monkeypatch.setattr(Agent, "CONTAINER_CLOSE_DRAIN", 15)

    def startup(self, *args, **kwargs):
        starting.set()
        assert self._cancelled.wait(timeout=10)
        cancelled.set()

    def slow_destroy(self, vm):
        time.sleep(0.15)
        result = original(self, vm)
        complete.set()
        return result

    monkeypatch.setattr(AppleContainerBackend, "copy_in", startup)
    monkeypatch.setattr(AppleContainerBackend, "destroy", slow_destroy)
    result = asyncio.run(server.delegate(
        "write src/new.py", "test -f src/new.py", provider=LANE, wait_seconds=0,
        workspace=str(server.settings.workspace),
    ))
    assert starting.wait(timeout=15)
    response = asyncio.run(server.cancel(result["agent_id"]))
    assert cancelled.is_set() and complete.is_set()
    assert response["closed"] and not response["cleanup_pending"]
    assert response["runs"][0]["state"] == "cancelled"
    assert not any(lane_env.resources().values()) and not lane_env.worker_runs()
    assert any(r.get("op") == "destroy" for r in read_trace(routed.trace.path))
    assert not json.loads(Path(result["done_file"]).read_text())["verified"]


def test_no_early_verified_result_during_teardown(routed, lane_env, monkeypatch):
    ready = threading.Event()
    release = threading.Event()
    original = AppleContainerBackend.destroy

    def delayed(self, vm):
        ready.set()
        assert release.wait(timeout=20)
        return original(self, vm)

    monkeypatch.setattr(AppleContainerBackend, "destroy", delayed)
    result = asyncio.run(server.delegate(
        "write src/new.py", "test -f src/new.py", provider=LANE, wait_seconds=0,
        workspace=str(server.settings.workspace),
    ))
    rid = result["run_id"]
    try:
        assert ready.wait(timeout=20)
        assert not Path(result["done_file"]).exists()
        pending = asyncio.run(server.await_run(rid, 0.01))
        assert pending["state"] == "working" and pending["phase"] == "finalizing"
        assert not pending.get("verified") and "cancel" not in pending["hint"]
        assert asyncio.run(server.transcript(rid))["state"] == "working"
        agent = asyncio.run(server.list_agents())["agents"][0]
        assert agent["state"] == "busy" and agent["runs"][0]["state"] == "working"
    finally:
        release.set()
    done = asyncio.run(server.await_run(rid, 15))
    assert done["state"] == "completed" and done["verified"]
    asyncio.run(server.cancel(done["agent_id"]))
    assert json.loads(Path(done["done_file"]).read_text())["verified"]
    row, = [r for r in read_trace(routed.trace.path) if r["kind"] == "run"]
    assert row["state"] == "completed" and row["extra"]["verified"]
