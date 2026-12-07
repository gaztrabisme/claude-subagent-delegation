"""A container lane end to end through Registry (CONTRACT sections 1, 3, 5, 6, 7).

The fake `container` really runs the in-image `claude` (the fake claude) and the
verification command against the volume. The slot proxy is a recording stub.
"""

from __future__ import annotations

import json
from typing import Any

import pytest

from subagent.runs import COMPLETED, COMPLETED_UNVERIFIED, FAILED, Registry
from subagent.telemetry.trace import Trace

from .conftest import (
    LANE,
    NODE_TAG,
    UPSTREAM_KEY,
    UPSTREAM_URL,
    container_provider,
    exec_log,
    read_trace,
    wait,
)

VERIFY_OK = "test -f src/new.py"


def go(tmp_path, settings, worktree, verification: str = VERIFY_OK, *, agent_name: str = "p3"):
    trace_path = tmp_path / "trace.jsonl"
    reg = Registry(settings, start_reaper=False, trace=Trace(trace_path))
    try:
        agent = reg.create_agent(agent_name, worktree, provider=LANE)
        run = wait(agent.delegate("do it", verification))
    finally:
        reg.shutdown()
    return run, trace_path


@pytest.fixture
def no_host_claude(monkeypatch):
    """Any host claude spawn is a failure: a container lane never runs on the host."""
    spawned: list[Any] = []

    def spawn(argv, env, cwd):
        spawned.append(argv)
        raise AssertionError(f"host claude spawned: {argv[:3]}")

    monkeypatch.setattr("subagent.providers.claude._spawn_claude", spawn)
    return spawned


def _env_map(call: dict) -> dict[str, str]:
    return dict(item.split("=", 1) for item in call["parsed"]["env"])


def test_container_lane_completes_and_returns_the_results(
    make_lane_settings, lane_env, tmp_path, worktree, no_host_claude
):
    run, _ = go(tmp_path, make_lane_settings(), worktree)
    assert run.state == COMPLETED, (run.state, run.error)
    assert (worktree / "src" / "new.py").read_text() == "VALUE = 42\n"
    assert "worker finished in the container" in run.result_text
    assert run.usage.input == 100 and run.usage.output == 40
    assert no_host_claude == []
    assert len(lane_env.worker_runs()) == 1
    assert [e["command"][0] for e in exec_log(lane_env)][0] == "claude"


def test_slot_is_destroyed_after_a_run(
    make_lane_settings, lane_env, tmp_path, worktree, proxy
):
    go(tmp_path, make_lane_settings(), worktree)
    assert lane_env.resources() == {"networks": [], "volumes": [], "containers": []}
    assert proxy.started == 1 and proxy.stopped == 1
    assert lane_env.forbidden_calls() == []


def test_worker_gets_the_slot_token_and_no_other_credential(
    make_lane_settings, lane_env, tmp_path, worktree, proxy, monkeypatch
):
    for name, value in {"ANTHROPIC_API_KEY": "sk-ant-hostsecret-111",
                        "GITHUB_TOKEN": "ghp_hostsecret444"}.items():
        monkeypatch.setenv(name, value)
    go(tmp_path, make_lane_settings(), worktree)
    (call,) = lane_env.worker_runs()
    env = _env_map(call)
    assert len(proxy.calls) == 1
    assert env["ANTHROPIC_AUTH_TOKEN"] == proxy.calls[0]["token"]
    assert env["ANTHROPIC_BASE_URL"].startswith("http://")
    assert UPSTREAM_URL not in env["ANTHROPIC_BASE_URL"]
    assert not [k for k in env if k not in {"ANTHROPIC_BASE_URL", "ANTHROPIC_AUTH_TOKEN"}
                and any(w in k.upper() for w in ("KEY", "TOKEN", "SECRET", "AUTH"))]
    calls_text = (lane_env.state / "calls.jsonl").read_text()
    for secret in (UPSTREAM_KEY, "hostsecret"):
        assert secret not in calls_text
    assert call["parsed"]["other"]["network"] != "none"
    assert call["parsed"]["command"][0] == "claude"
    assert "--settings" not in call["parsed"]["command"]


def test_upstream_key_lives_only_in_the_proxy_route(
    make_lane_settings, lane_env, tmp_path, worktree, proxy
):
    go(tmp_path, make_lane_settings(), worktree)
    (call,) = proxy.calls
    (route,) = call["routes"]
    assert route.upstream_base == UPSTREAM_URL
    assert UPSTREAM_KEY in "".join(route.inject_headers.values())


def test_verification_runs_in_a_separate_network_none_container(
    make_lane_settings, lane_env, tmp_path, worktree
):
    go(tmp_path, make_lane_settings(), worktree)
    (worker,) = lane_env.worker_runs()
    (verify,) = lane_env.named_runs("subagent-verify-")
    assert verify["parsed"]["other"]["name"] != worker["parsed"]["other"]["name"]
    assert verify["parsed"]["other"]["network"] == "none"
    assert [v for v in verify["parsed"]["volumes"] if v.endswith(":/workspace")] == \
        [v for v in worker["parsed"]["volumes"] if v.endswith(":/workspace")]
    assert VERIFY_OK in " ".join(verify["parsed"]["command"])
    env = _env_map(verify) if verify["parsed"]["env"] else {}
    assert not [k for k in env if k.startswith("ANTHROPIC")]
    calls = lane_env.calls()
    order = [c for c in calls if c["sub"] == "run"]
    assert order.index(worker) < order.index(verify)


def test_verification_exit_code_and_output_come_back(
    make_lane_settings, lane_env, tmp_path, worktree
):
    run, _ = go(tmp_path, make_lane_settings(), worktree, "echo verify-says-hi; exit 3")
    assert run.state == COMPLETED_UNVERIFIED
    result = run.verification_result
    assert result.passed is False
    assert result.exit_code == 3
    assert "verify-says-hi" in result.output


@pytest.mark.parametrize(
    "command, state, passed",
    [
        ("grep -q 'VALUE = 42' src/new.py", COMPLETED, True),
        ("test -f src/missing.py", COMPLETED_UNVERIFIED, False),
    ],
)
def test_verification_sees_what_the_worker_wrote(
    make_lane_settings, lane_env, tmp_path, worktree, command, state, passed
):
    run, _ = go(tmp_path, make_lane_settings(), worktree, command)
    assert run.state == state
    assert run.verification_result.passed is passed
    assert (run.verification_result.exit_code == 0) is passed


def test_results_come_back_even_when_verification_fails(
    make_lane_settings, lane_env, tmp_path, worktree
):
    run, _ = go(tmp_path, make_lane_settings(), worktree, "false")
    assert run.state == COMPLETED_UNVERIFIED
    assert (worktree / "src" / "new.py").exists()
    assert lane_env.resources() == {"networks": [], "volumes": [], "containers": []}


def test_protected_files_do_not_come_back(make_lane_settings, lane_env, tmp_path, worktree):
    (tmp_path / "evil.sh").write_text(
        "mkdir -p src tests\n"
        "echo 'VALUE = 1' > src/new.py\n"
        "echo 'def test_a():\\n    assert False' > tests/test_a.py\n"
    )
    lane_env.scenario(claude_script=str(tmp_path / "evil.sh"))
    before = (worktree / "tests" / "test_a.py").read_text()
    settings = make_lane_settings(loop={"extra_protected": ["tests/test_a.py"]})
    go(tmp_path, settings, worktree)
    assert (worktree / "tests" / "test_a.py").read_text() == before
    assert (worktree / "src" / "new.py").read_text() == "VALUE = 1\n"


def test_container_runs_bypass_the_host_guard_and_sandbox(
    make_lane_settings, lane_env, tmp_path, worktree, monkeypatch
):
    def boom(*a, **k):
        raise AssertionError("host-only machinery used by a container run")

    monkeypatch.setattr("subagent.runs.run_verification", boom)
    monkeypatch.setattr("subagent.sandbox.live_egress_ports", boom)
    monkeypatch.setattr("subagent.runs.wrap_argv", boom)
    monkeypatch.setattr("subagent.runs.Agent._start_egress_proxy", boom)
    run, trace_path = go(tmp_path, make_lane_settings(), worktree)
    assert run.state == COMPLETED, (run.state, run.error)
    assert [r for r in read_trace(trace_path) if r["kind"] == "verdict"] == []


def test_host_lanes_keep_the_guard_and_host_verification(
    make_lane_settings, lane_env, tmp_path, worktree, monkeypatch
):
    argvs: list[list[str]] = []

    class Proc:
        def __init__(self, argv, env):
            self.argv, self.env = argv, env

        def events(self):
            yield {"type": "system", "subtype": "init", "session_id": "s1"}
            yield {"type": "result", "subtype": "success", "is_error": False, "result": "ok",
                   "session_id": "s1", "usage": {"input_tokens": 1, "output_tokens": 1},
                   "num_turns": 1}

        def kill(self):
            pass

    def spawn(argv, env, cwd):
        argvs.append(argv)
        return Proc(argv, env)

    monkeypatch.setattr("subagent.providers.claude._spawn_claude", spawn)
    host = {"driver": "claude", "base_url": UPSTREAM_URL, "model": "m1",
            "api_key_env": "P3_UPSTREAM_KEY", "binary": "/bin/echo",
            "pricing": {"kind": "flat_plan"}}
    settings = make_lane_settings(provider=host)
    run, _ = go(tmp_path, settings, worktree, "true")
    assert run.state == COMPLETED
    assert argvs and "--settings" in argvs[0]
    assert lane_env.calls() == []


@pytest.mark.parametrize(
    "reason, arrange",
    [
        ("image_unlocked", lambda env, tmp: (tmp / "vm_images.lock").write_text("{}")),
        ("image_digest_mismatch",
         lambda env, tmp: env.add_image("subagent-claude:v1", "sha256:" + "b" * 64)),
        ("image_missing", lambda env, tmp: env.remove_image("subagent-claude:v1")),
    ],
)
def test_a_failed_spawn_gate_refuses_the_lane_and_never_runs_on_the_host(
    make_lane_settings, lane_env, tmp_path, worktree, no_host_claude, reason, arrange
):
    arrange(lane_env, tmp_path)
    run, trace_path = go(tmp_path, make_lane_settings(), worktree)
    assert run.state == FAILED
    assert reason in str(run.error), run.error
    assert no_host_claude == []
    assert lane_env.worker_runs() == []
    assert exec_log(lane_env) == []
    assert not (worktree / "src" / "new.py").exists()
    assert lane_env.resources() == {"networks": [], "volumes": [], "containers": []}


def test_a_missing_container_cli_refuses_the_lane(
    make_lane_settings, lane_env, tmp_path, worktree, no_host_claude
):
    settings = make_lane_settings(vm={"container_bin": "/nonexistent/container"})
    run, _ = go(tmp_path, settings, worktree)
    assert run.state == FAILED
    assert "cli_unavailable" in str(run.error), run.error
    assert no_host_claude == []


def test_a_failed_canary_refuses_the_lane(
    make_lane_settings, lane_env, tmp_path, worktree, no_host_claude
):
    lane_env.scenario(execute=False, canary="fail")
    run, _ = go(tmp_path, make_lane_settings(vm={"canary": "live"}), worktree)
    assert run.state == FAILED
    assert "canary_failed" in str(run.error), run.error
    assert no_host_claude == []
    assert lane_env.worker_runs() == []


def test_cancel_stops_the_container_and_destroys_the_slot(
    make_lane_settings, lane_env, tmp_path, worktree, proxy, no_host_claude
):
    import time

    lane_env.scenario(execute=False, run_hang=True)
    reg = Registry(make_lane_settings(), start_reaper=False)
    try:
        agent = reg.create_agent("p3", worktree, provider=LANE)
        run = agent.delegate("hang", "true")
        deadline = time.monotonic() + 15
        while not lane_env.worker_runs() and time.monotonic() < deadline:
            time.sleep(0.05)
        assert lane_env.worker_runs(), "the worker container never started"
        agent.close()
        assert run.done.wait(20), (run.state, run.error)
    finally:
        reg.shutdown()
    assert run.state != COMPLETED
    assert lane_env.resources() == {"networks": [], "volumes": [], "containers": []}
    assert proxy.stopped == proxy.started == 1


def test_a_second_locked_image_runs_verification(
    make_lane_settings, lane_env, tmp_path, worktree
):
    settings = make_lane_settings(provider=container_provider(verify_image=NODE_TAG))
    run, _ = go(tmp_path, settings, worktree)
    assert run.state == COMPLETED, (run.state, run.error)
    (worker,) = lane_env.worker_runs()
    (verify,) = lane_env.named_runs("subagent-verify-")
    assert worker["parsed"]["image"] == "subagent-claude:v1"
    assert verify["parsed"]["image"] == NODE_TAG
    assert verify["parsed"]["other"]["network"] == "none"


@pytest.mark.parametrize(
    "reason, arrange",
    [
        ("image_unlocked",
         lambda env, tmp: (tmp / "vm_images.lock").write_text(
             json.dumps({"subagent-claude:v1": "sha256:" + "a" * 64}))),
        ("image_digest_mismatch",
         lambda env, tmp: env.add_image(NODE_TAG, "sha256:" + "b" * 64)),
        ("image_missing", lambda env, tmp: env.remove_image(NODE_TAG)),
    ],
)
def test_an_unlocked_verify_image_refuses_the_run_before_the_worker_starts(
    make_lane_settings, lane_env, tmp_path, worktree, no_host_claude, reason, arrange
):
    arrange(lane_env, tmp_path)
    settings = make_lane_settings(provider=container_provider(verify_image=NODE_TAG))
    run, _ = go(tmp_path, settings, worktree)
    assert run.state == FAILED
    assert reason in str(run.error), run.error
    assert lane_env.worker_runs() == []
    assert exec_log(lane_env) == []
    assert no_host_claude == []


def test_trace_keeps_run_cost_and_adds_the_vm_events(
    make_lane_settings, lane_env, tmp_path, worktree, proxy
):
    run, trace_path = go(tmp_path, make_lane_settings(), worktree)
    records = read_trace(trace_path)
    ops = [r["op"] for r in records if r["kind"] == "vm"]
    assert {"create", "copy_in", "run", "verify", "copy_out", "destroy"} <= set(ops)
    assert ops.index("create") < ops.index("copy_in") < ops.index("run") < ops.index("verify")
    assert ops.index("run") < ops.index("copy_out")
    assert ops[-1] == "destroy"
    summaries = [r for r in records if r["kind"] == "run"]
    assert len(summaries) == 1
    summary = summaries[0]
    assert summary["provider"] == LANE and summary["state"] == COMPLETED
    assert summary["usage"]["input"] == 100 and summary["usage"]["output"] == 40
    assert summary["verification_passed"] is True
    text = trace_path.read_text()
    assert proxy.calls[0]["token"] not in text
    assert UPSTREAM_KEY not in text
