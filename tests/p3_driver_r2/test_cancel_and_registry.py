"""No copy_out after a cancel; the worktree registry is owned by the caller (REVIEW-P3-claude-r1 3, 5)."""

from __future__ import annotations

import time

from subagent.runs import COMPLETED, FAILED, Registry
from subagent.telemetry.trace import Trace
from subagent.vm import WorktreeRegistry
from tests.p3_driver.conftest import LANE, read_trace, wait

EMPTY = {"networks": [], "volumes": [], "containers": []}


def _settled(env, timeout=30):
    deadline = time.monotonic() + timeout
    while env.resources() != EMPTY and time.monotonic() < deadline:
        time.sleep(0.05)
    return env.resources() == EMPTY


def test_a_cancel_during_verification_writes_nothing_to_the_host(
    make_lane_settings, lane_env, tmp_path, worktree
):
    trace_path = tmp_path / "trace.jsonl"
    reg = Registry(make_lane_settings(), start_reaper=False, trace=Trace(trace_path))
    try:
        agent = reg.create_agent("p3", worktree, provider=LANE)
        run = agent.delegate("do it", "sleep 3")
        deadline = time.monotonic() + 20
        while not lane_env.named_runs("subagent-verify-") and time.monotonic() < deadline:
            time.sleep(0.05)
        assert lane_env.named_runs("subagent-verify-"), "verification never started"
        agent.close()
        assert run.done.wait(30)
        assert _settled(lane_env), "the slot was not destroyed after the cancel"
    finally:
        reg.shutdown()
    assert run.state != COMPLETED
    assert not (worktree / "src" / "new.py").exists()
    copies = [r for r in read_trace(trace_path) if r["kind"] == "vm" and r["op"] == "copy_out"]
    assert copies == []


def test_an_unregistered_target_is_refused_even_when_the_run_asks_for_it(
    make_lane_settings, lane_env, tmp_path, worktree
):
    caller = WorktreeRegistry()
    reg = Registry(make_lane_settings(), start_reaper=False, worktrees=caller)
    try:
        agent = reg.create_agent("p3", worktree, provider=LANE)
        run = wait(agent.delegate("do it", "true"))
    finally:
        reg.shutdown()
    assert run.state == FAILED
    assert "worktree_not_registered" in str(run.error), run.error
    assert worktree not in caller
    assert lane_env.worker_runs() == []
    assert lane_env.resources() == EMPTY
    assert not (worktree / "src" / "new.py").exists()


def test_a_run_never_adds_itself_to_the_callers_registry(
    make_lane_settings, lane_env, tmp_path, worktree
):
    caller = WorktreeRegistry()
    caller.register(worktree)
    reg = Registry(make_lane_settings(), start_reaper=False, worktrees=caller)
    try:
        agent = reg.create_agent("p3", worktree, provider=LANE)
        first = wait(agent.delegate("do it", "true"))
        assert first.state == COMPLETED, (first.state, first.error)
        caller.unregister(worktree)
        second = wait(agent.submit("again", verification="true"))
    finally:
        reg.shutdown()
    assert second.state == FAILED
    assert "worktree_not_registered" in str(second.error), second.error
    assert worktree not in caller


def test_the_heuristic_applies_only_when_no_registry_is_given(
    make_lane_settings, lane_env, tmp_path, worktree
):
    reg = Registry(make_lane_settings(), start_reaper=False)
    try:
        agent = reg.create_agent("p3", worktree, provider=LANE)
        run = wait(agent.delegate("do it", "true"))
    finally:
        reg.shutdown()
    assert run.state == COMPLETED, (run.state, run.error)
