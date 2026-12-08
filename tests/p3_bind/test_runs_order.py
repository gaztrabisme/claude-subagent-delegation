"""Through runs.py: the holder runs before the bridge proxy is built and started (SPEC 5, 6).

The real `bridge_proxy` runs (it calls `ensure_gateway`); only the BridgeProxy class is stubbed.
"""

from __future__ import annotations

import pytest

from subagent.runs import COMPLETED, FAILED, Registry
from subagent.telemetry.trace import Trace

from tests.p3_driver.conftest import wait

from .conftest import EMPTY, LANE

HOLDER = "subagent-hold-1"


def _go(tmp_path, settings, worktree):
    reg = Registry(settings, start_reaper=False, trace=Trace(tmp_path / "trace.jsonl"))
    try:
        agent = reg.create_agent("p3bind", worktree, provider=LANE)
        return wait(agent.delegate("do it", "test -f src/new.py"))
    finally:
        reg.shutdown()


def test_holder_is_running_when_the_proxy_is_built_and_started(
        make_lane_settings, lane_env, tmp_path, worktree, proxy):
    run = _go(tmp_path, make_lane_settings(), worktree)
    assert run.state == COMPLETED, (run.state, run.error)
    assert len(proxy["built"]) == 1 and len(proxy["started"]) == 1
    assert proxy["built"][0].get(HOLDER) == "running"
    assert proxy["started"][0].get(HOLDER) == "running"


def test_holder_start_precedes_the_proxy_in_the_call_log(
        make_lane_settings, lane_env, tmp_path, worktree, proxy):
    _go(tmp_path, make_lane_settings(), worktree)
    names = [str(c["parsed"]["other"].get("name", "")) for c in lane_env.runs()]
    assert HOLDER in names
    assert names.index(HOLDER) < names.index("subagent-run-1")


def test_a_finished_run_leaves_no_holder(make_lane_settings, lane_env, tmp_path, worktree, proxy):
    _go(tmp_path, make_lane_settings(), worktree)
    assert lane_env.resources() == EMPTY


def test_holder_failure_ends_the_run_without_a_proxy_or_worker(
        make_lane_settings, lane_env, tmp_path, worktree, proxy, monkeypatch):
    """Only the holder start fails: copy_in, the proxy and the worker are never reached."""
    from subagent.vm import AppleContainerBackend

    original = AppleContainerBackend._run_cli

    def run_cli(self, argv, **kw):
        if argv and argv[0] == "run" and any(
                str(x).startswith("subagent-hold-") for x in argv):
            return 1, b"", b"simulated holder start failure"
        return original(self, argv, **kw)

    monkeypatch.setattr(AppleContainerBackend, "_run_cli", run_cli)
    run = _go(tmp_path, make_lane_settings(), worktree)
    assert run.state == FAILED, (run.state, run.error)
    assert proxy["built"] == [] and proxy["start_calls"] == 0
    assert lane_env.worker_runs() == []
    assert lane_env.resources() == EMPTY
