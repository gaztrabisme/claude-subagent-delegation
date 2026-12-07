"""Container lanes never run on the host, in boot or through fallback (REVIEW-P3-neon-r1 1, 2)."""

from __future__ import annotations

import pytest

from subagent.runs import FAILED, Registry
from subagent.telemetry.trace import Trace
from tests.p3_driver.conftest import (
    UPSTREAM_KEY,
    UPSTREAM_URL,
    container_provider,
    read_trace,
    wait,
)

EMPTY = {"networks": [], "volumes": [], "containers": []}
HOST_KEY = "host-lane-secret-1a2b3c"


def host_lane(**over):
    table = {
        "driver": "claude", "base_url": "http://host-upstream.invalid/anthropic", "model": "h1",
        "api_key_env": "P3_HOST_KEY", "binary": "/bin/echo", "pricing": {"kind": "flat_plan"},
    }
    table.update(over)
    return table


@pytest.fixture
def host_spawns(monkeypatch):
    spawned: list[list[str]] = []

    def spawn(argv, env, cwd):
        spawned.append(list(argv))
        raise AssertionError(f"host claude spawned: {argv[:3]}")

    monkeypatch.setattr("subagent.providers.claude._spawn_claude", spawn)
    return spawned


def run_on(tmp_path, settings, worktree, provider, verification="true"):
    reg = Registry(settings, start_reaper=False, trace=Trace(tmp_path / "trace.jsonl"))
    try:
        agent = reg.create_agent("p3", worktree, provider=provider)
        return wait(agent.delegate("do it", verification))
    finally:
        reg.shutdown()


def test_a_host_lane_never_falls_back_into_a_container_lane_on_the_host(
    make_lane_settings, lane_env, tmp_path, worktree, host_spawns, monkeypatch
):
    # glm has no key, so the walk moves on; deepseek is the container lane in the chain.
    monkeypatch.delenv("P3_HOST_KEY", raising=False)
    tables = {
        "glm": host_lane(),
        "deepseek": container_provider(binary="/bin/echo"),
    }
    settings = make_lane_settings(providers=tables)
    run = run_on(tmp_path, settings, worktree, "glm")
    assert run.state == FAILED, (run.state, run.error)
    assert host_spawns == [], "a container lane ran on the host through fallback"
    assert lane_env.worker_runs() == []
    assert lane_env.resources() == EMPTY
    hops = [r for r in read_trace(tmp_path / "trace.jsonl") if r["kind"] == "hop"]
    assert not [h for h in hops if h["lane"] == "deepseek" and h["outcome"] == "ran"], hops


def test_a_closed_host_lane_does_not_hand_its_run_to_a_container_lane(
    make_lane_settings, lane_env, tmp_path, worktree, host_spawns, monkeypatch
):
    monkeypatch.setenv("P3_HOST_KEY", HOST_KEY)
    tables = {"glm": host_lane(base_url="http://127.0.0.1:9/anthropic"),
              "deepseek": container_provider(binary="/bin/echo")}
    settings = make_lane_settings(providers=tables)
    run = run_on(tmp_path, settings, worktree, "glm")
    # Whatever happens to the host lane, the container lane is not this run's second hop.
    assert lane_env.worker_runs() == []
    assert all("subagent-claude" not in " ".join(a) for a in host_spawns)
    assert UPSTREAM_KEY not in str(run.error)
    assert run.state in (FAILED, "completed", "completed_unverified", "cancelled")
    lanes = [r["lane"] for r in read_trace(tmp_path / "trace.jsonl") if r["kind"] == "run"]
    assert "deepseek" not in lanes


def test_a_container_lane_never_falls_back_onto_the_host(
    make_lane_settings, lane_env, tmp_path, worktree, host_spawns, monkeypatch
):
    monkeypatch.setenv("P3_HOST_KEY", HOST_KEY)
    (tmp_path / "vm_images.lock").write_text("{}")  # the container lane's gate refuses
    tables = {"deepseek": container_provider(), "glm": host_lane()}
    settings = make_lane_settings(providers=tables)
    run = run_on(tmp_path, settings, worktree, "deepseek")
    assert run.state == FAILED
    assert "image_unlocked" in str(run.error), run.error
    assert host_spawns == []
    assert lane_env.worker_runs() == []


def test_boot_of_a_container_lane_never_touches_the_host_claude(
    make_lane_settings, lane_env, tmp_path, worktree, host_spawns, monkeypatch
):
    import subprocess

    probed: list[str] = []
    real = subprocess.run

    def spy(args, *a, **kw):
        first = args[0] if isinstance(args, (list, tuple)) and args else args
        if first == "/nonexistent/host-claude":
            probed.append(first)
        return real(args, *a, **kw)

    monkeypatch.setattr("subagent.providers.claude.subprocess.run", spy)
    settings = make_lane_settings()  # binary = /nonexistent/host-claude
    reg = Registry(settings, start_reaper=False)
    try:
        agent = reg.create_agent("p3", worktree, provider="cbox")
        assert agent.wait_ready(10) is None, agent.wait_ready(0)
        hooks = settings.agent_home(agent.agent_id) / "settings.json"
        assert not hooks.exists(), "host guard hooks were written for a container lane"
    finally:
        reg.shutdown()
    assert probed == [], "the host claude binary was probed"


def test_a_ready_container_lane_then_runs_through_the_container(
    make_lane_settings, lane_env, tmp_path, worktree, host_spawns
):
    reg = Registry(make_lane_settings(), start_reaper=False)
    try:
        agent = reg.create_agent("p3", worktree, provider="cbox")
        assert agent.wait_ready(10) is None
        run = wait(agent.delegate("do it", "test -f src/new.py"))
    finally:
        reg.shutdown()
    assert run.state == "completed", (run.state, run.error)
    assert host_spawns == []
    assert UPSTREAM_URL not in str(run.error)
