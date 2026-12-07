"""Through runs.py: the holder runs before the bridge proxy is built and started (SPEC 5, 6)."""

from __future__ import annotations

import pytest

from subagent.runs import COMPLETED, FAILED, Registry
from subagent.telemetry.trace import Trace

from tests.p3_driver.conftest import wait

from .conftest import EMPTY, LANE

HOLDER = "subagent-hold-1"


@pytest.fixture
def order(monkeypatch, lane_env, proxy):
    """Snapshot the fake's containers at the moment the proxy is built and started."""
    from subagent.vm import AppleContainerBackend

    from tests.p3_driver.conftest import StubProxy

    seen: dict[str, list] = {"built": [], "started": []}
    real_bridge = AppleContainerBackend.bridge_proxy

    def snap() -> dict[str, str]:
        return {n: c["state"] for n, c in lane_env.state_json()["containers"].items()}

    def bridge_proxy(self, vm, routes, **kwargs):
        seen["built"].append(snap())
        return real_bridge(self, vm, routes, **kwargs)

    real_start = StubProxy.start

    def start(self):
        seen["started"].append(snap())
        return real_start(self)

    monkeypatch.setattr(AppleContainerBackend, "bridge_proxy", bridge_proxy)
    monkeypatch.setattr(StubProxy, "start", start)
    return seen


def _go(tmp_path, settings, worktree):
    reg = Registry(settings, start_reaper=False, trace=Trace(tmp_path / "trace.jsonl"))
    try:
        agent = reg.create_agent("p3bind", worktree, provider=LANE)
        return wait(agent.delegate("do it", "test -f src/new.py"))
    finally:
        reg.shutdown()


def test_holder_is_running_when_the_proxy_is_built_and_started(
        make_lane_settings, lane_env, tmp_path, worktree, order):
    run = _go(tmp_path, make_lane_settings(), worktree)
    assert run.state == COMPLETED, (run.state, run.error)
    assert len(order["built"]) == 1 and len(order["started"]) == 1
    assert order["built"][0].get(HOLDER) == "running"
    assert order["started"][0].get(HOLDER) == "running"


def test_holder_start_precedes_the_proxy_in_the_call_log(
        make_lane_settings, lane_env, tmp_path, worktree, order):
    _go(tmp_path, make_lane_settings(), worktree)
    names = [str(c["parsed"]["other"].get("name", "")) for c in lane_env.runs()]
    assert HOLDER in names
    assert names.index(HOLDER) < names.index("subagent-run-1")


def test_a_finished_run_leaves_no_holder(make_lane_settings, lane_env, tmp_path, worktree, order):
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
    assert proxy.started == 0 and proxy.calls == []
    assert lane_env.worker_runs() == []
    assert not [c for c in lane_env.runs()
                if str(c["parsed"]["other"].get("name", "")).startswith("subagent-xfer-")]
    assert lane_env.resources() == EMPTY
