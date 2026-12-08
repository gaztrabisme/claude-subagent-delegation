"""SPEC 1b through runs.py: a container-lane run whose bridge does not answer fails before any
worker execution, with `bridge_unreachable` in its error. The BridgeProxy itself is stubbed (a
test cannot bind 10.77.x.1); the slot bridge is a 127.0.0.1 listener the fake's probe dials."""

from __future__ import annotations

import pytest

from subagent.runs import COMPLETED, FAILED, Registry
from subagent.telemetry.trace import Trace
from tests.p3_driver.conftest import LANE, exec_log, read_trace, wait

from .conftest import probes


def _go(tmp_path, settings, worktree):
    reg = Registry(settings, start_reaper=False, trace=Trace(tmp_path / "trace.jsonl"))
    try:
        agent = reg.create_agent("bridge1", worktree, provider=LANE)
        return wait(agent.delegate("do it", "test -f src/new.py"), timeout=90)
    finally:
        reg.shutdown()


@pytest.fixture
def live_settings(make_lane_settings):
    return make_lane_settings(vm={"canary": "live", "canary_timeout": 15})


@pytest.mark.parametrize("mode", ["eof", "rst", "refused"])
def test_an_unreachable_bridge_fails_the_run_before_the_worker(
        live_settings, lane_env, listener, tmp_path, worktree, mode):
    srv = listener(mode)
    lane_env.scenario(bridge_listen=srv.address, bridge_timeout=1.0)
    run = _go(tmp_path, live_settings, worktree)
    assert run.state == FAILED, (run.state, run.error)
    assert "bridge_unreachable" in (run.error or ""), run.error
    assert lane_env.worker_runs() == []
    assert exec_log(lane_env) == [], "the worker command must never execute"
    gates = [r for r in read_trace(tmp_path / "trace.jsonl")
             if r.get("op") == "gate" and r.get("reason") == "bridge_unreachable"]
    assert gates, "the refusal must be in the trace"


def test_an_answering_bridge_completes_and_was_really_probed(
        live_settings, lane_env, listener, tmp_path, worktree):
    srv = listener("http403")
    lane_env.scenario(bridge_listen=srv.address, bridge_timeout=1.0)
    run = _go(tmp_path, live_settings, worktree)
    assert run.state == COMPLETED, (run.state, run.error)
    assert len(srv.requests()) == 1
    assert len(probes(lane_env)) == 1
    assert len(lane_env.worker_runs()) == 1
