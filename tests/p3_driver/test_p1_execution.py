"""Execution caps must govern real work and never leave a slot in use."""

import asyncio
import json
import time

import pytest

from subagent import mcp_server
from subagent.runs import CANCELLED, FAILED, Agent, Registry, RegistryError
from subagent.telemetry.trace import Trace
from subagent.vm import AppleContainerBackend

from .conftest import LANE, container_provider, read_trace, wait

EMPTY = {"networks": [], "volumes": [], "containers": []}


@pytest.mark.parametrize("driver", ["dsh", "antigravity", "codex", "grok"])
def test_unsupported_step_limit_rejected(driver):
    Agent.validate_caps(1, None, driver=driver)
    with pytest.raises(RegistryError, match="max_steps is unsupported"):
        Agent.validate_caps(None, 5, driver=driver)


def test_capped_deepseek_rejected_before_slot_acquired(
    make_lane_settings, worktree, lane_env, monkeypatch,
):
    settings = make_lane_settings(provider=container_provider(driver="dsh"))
    reg = Registry(settings, start_reaper=False)
    monkeypatch.setattr(mcp_server, "registry", reg)
    monkeypatch.setattr(mcp_server, "settings", settings)
    try:
        with pytest.raises(mcp_server.ToolError, match="max_steps is unsupported"):
            asyncio.run(mcp_server.delegate(
                "make module", "test -f src/new.py", provider=LANE,
                workspace=str(worktree), max_steps=1,
            ))
        assert not reg.agents()
        assert not lane_env.worker_runs()
        assert lane_env.resources() == EMPTY
    finally:
        reg.shutdown()


@pytest.mark.parametrize("cause", ["steps", "timeout", "cancel"])
def test_stopped_run_cannot_verify_or_copy_out(
    make_lane_settings, worktree, lane_env, proxy, tmp_path, cause,
):
    lane_env.scenario(
        execute=False, run_hang=cause != "steps",
        run_stdout=json.dumps({
            "type": "result", "subtype": "error_max_turns", "num_turns": 1, "is_error": True,
        }),
    )
    path = tmp_path / "trace.jsonl"
    reg = Registry(make_lane_settings(), start_reaper=False, trace=Trace(path))
    try:
        agent = reg.create_agent("limited", worktree, provider=LANE)
        run = agent.delegate("create", "test -f src/new.py", max_steps=1,
                             timeout=6 if cause == "timeout" else 30)
        if cause == "cancel":
            until = time.monotonic() + 20
            while not lane_env.worker_runs() and time.monotonic() < until:
                time.sleep(0.05)
            agent.close()
        wait(run)
        assert run.state == (CANCELLED if cause == "cancel" else FAILED), run.error
        assert run.finish_reason == cause, run.error
        assert run.verified is False
        (worker,) = lane_env.worker_runs()
        argv = worker["parsed"]["command"]
        assert argv[argv.index("--max-turns") + 1] == "1"
        assert not lane_env.named_runs("subagent-verify-")
        assert not (worktree / "src/new.py").exists()
        assert proxy.started == proxy.stopped == 1
        assert lane_env.resources() == EMPTY
        records = read_trace(path)
        (record,) = [r for r in records if r["kind"] == "run"]
        assert not record["extra"]["verified"]
        if cause != "cancel":
            assert record["extra"]["overrun"] == {
                "kind": cause, "limit": 6 if cause == "timeout" else 1,
            }
        assert not [r for r in records if r.get("op") == "copy_out"]
    finally:
        reg.shutdown()


def test_deadline_rechecked_after_restoring_verifier_inputs(
    make_lane_settings, worktree, lane_env, monkeypatch,
):
    original = AppleContainerBackend.restore_protected

    def expire(self, *args, **kw):
        result = original(self, *args, **kw)
        self.run_deadline = time.time() - 1
        return result

    monkeypatch.setattr(AppleContainerBackend, "restore_protected", expire)
    reg = Registry(make_lane_settings(), start_reaper=False)
    try:
        agent = reg.create_agent("deadline", worktree, provider=LANE)
        run = wait(agent.delegate("module", "test -f src/new.py", timeout=30))
        assert run.state == FAILED and run.finish_reason == "timeout"
        assert not run.verified
        assert not lane_env.named_runs("subagent-verify-")
        assert not (worktree / "src/new.py").exists()
        assert lane_env.resources() == EMPTY
    finally:
        reg.shutdown()


def test_cleanup_failure_cannot_be_reported_as_verified(
    make_lane_settings, worktree, lane_env, proxy, monkeypatch,
):
    original = AppleContainerBackend.destroy

    def destroyed_with_error(self, vm):
        original(self, vm)
        raise OSError("cleanup failed")

    monkeypatch.setattr(AppleContainerBackend, "destroy", destroyed_with_error)
    reg = Registry(make_lane_settings(), start_reaper=False)
    try:
        agent = reg.create_agent("cleanup", worktree, provider=LANE)
        run = wait(agent.delegate("module", "test -f src/new.py"))
        assert run.verification_result.passed
        assert run.state == FAILED and not run.verified
        assert "Cleanup failed" in run.error
        assert proxy.started == proxy.stopped == 1
        assert lane_env.resources() == EMPTY
    finally:
        reg.shutdown()
