"""A contained dsh lane through `Registry`: the worker container, its env, the slot proxy and the
run's result (SPEC section 5). The fake `container` prints the dsh streams; no VM, no proxy
socket, no dsh, no guard bridge, and no key leaves the host side."""

from __future__ import annotations

import json
from typing import Any

import pytest

from subagent.runs import COMPLETED, FAILED, Registry
from subagent.telemetry.trace import Trace

from .conftest import (
    API_KEY_HEADER,
    DEEPSEEK_BASE,
    DSH_MODEL,
    DSH_TAG,
    FAKE_KEY,
    GATEWAY_URL,
    GUARD_NAMES,
    LANE,
    ROLE_NAMES,
    TAG,
    WORKER_PATH,
    dsh_table,
    env_of,
    exec_log,
    play,
    read_trace,
    wait,
)


def go(tmp_path, settings, worktree, verification: str = "true", prompt: str = "do it"):
    reg = Registry(settings, start_reaper=False, trace=Trace(tmp_path / "trace.jsonl"))
    try:
        agent = reg.create_agent("p4d", worktree, provider=LANE)
        run = wait(agent.delegate(prompt, verification))
    finally:
        reg.shutdown()
    return run


@pytest.fixture
def no_host_dsh(monkeypatch):
    """The host driver (Seatbelt, guard bridge, approval socket) must never be reached."""
    spawned: list[Any] = []

    def spawn(self, cfg, settings, agent_id, prompt, cwd, session, model):
        spawned.append(prompt)
        raise AssertionError("host dsh spawned")

    def bridge():
        spawned.append("bridge")
        raise AssertionError("host dsh guard bridge looked up")

    monkeypatch.setattr("subagent.providers.dsh.DshProvider.spawn", spawn)
    monkeypatch.setattr("subagent.providers.dsh._bridge_bundle", bridge)
    return spawned


@pytest.fixture
def dsh_settings(make_lane_settings, dsh_env):
    return make_lane_settings(provider=dsh_table())


def test_the_worker_container_runs_the_dsh_image_with_the_dsh_argv(
    dsh_settings, dsh_env, tmp_path, worktree, proxy, no_host_dsh
):
    play(dsh_env, "success")
    run = go(tmp_path, dsh_settings, worktree, prompt="review the diff")
    assert run.state == COMPLETED, (run.state, run.error)
    (call,) = dsh_env.worker_runs()
    assert call["parsed"]["image"] == DSH_TAG
    assert call["parsed"]["command"] == ["subagent-dsh", DSH_MODEL, "review the diff"]
    argv = call["argv"]
    for flag in ("--read-only", "--tmpfs"):
        assert flag in argv, argv
    assert argv[argv.index("--cap-drop") + 1] == "ALL"
    assert argv[argv.index("--network") + 1] == "subagent-net-1"
    assert no_host_dsh == []


def test_the_worker_env_is_the_harness_env_plus_the_deepseek_role_only(
    dsh_settings, dsh_env, tmp_path, worktree, proxy, no_host_dsh
):
    play(dsh_env, "success")
    run = go(tmp_path, dsh_settings, worktree)
    assert run.state == COMPLETED, (run.state, run.error)
    env = env_of(dsh_env.worker_runs()[0])
    token = proxy.calls[0]["token"]
    assert env["DEEPSEEK_BASE_URL"] == GATEWAY_URL
    assert env["DEEPSEEK_API_KEY"] == token
    assert token != FAKE_KEY
    assert set(env) == {"DEEPSEEK_BASE_URL", "DEEPSEEK_API_KEY", "PATH", "HOME", "DSH_HOME",
                        "LANG", "TERM"}
    assert env["PATH"] == WORKER_PATH
    assert env["HOME"].startswith("/tmp/") and env["DSH_HOME"].startswith("/tmp/")
    assert not (ROLE_NAMES - {"DEEPSEEK_BASE_URL", "DEEPSEEK_API_KEY"}) & set(env)
    assert not GUARD_NAMES & set(env)


def test_the_slot_proxy_holds_the_deepseek_route_and_takes_the_token_in_x_api_key(
    dsh_settings, dsh_env, tmp_path, worktree, proxy, no_host_dsh
):
    from subagent import container_driver as cd

    play(dsh_env, "success")
    go(tmp_path, dsh_settings, worktree)
    (pcall,) = proxy.calls
    assert pcall["kwargs"] == {**cd.PROXY_CAPS, "api_key_header": API_KEY_HEADER}
    (route,) = pcall["routes"]
    assert route.name == "deepseek"
    assert route.upstream_base == DEEPSEEK_BASE
    assert route.inject_headers == {API_KEY_HEADER: FAKE_KEY}
    assert len(route.allow) == 1


def test_the_success_stream_becomes_the_runs_result_and_usage(
    dsh_settings, dsh_env, tmp_path, worktree, proxy, no_host_dsh
):
    play(dsh_env, "success")
    run = go(tmp_path, dsh_settings, worktree)
    assert run.state == COMPLETED, (run.state, run.error)
    assert run.result_text.strip() == "ok"
    assert run.usage.input == 200
    assert run.usage.output == 10


def test_the_upstream_key_reaches_no_container_trace_or_result(
    dsh_settings, dsh_env, tmp_path, worktree, proxy, no_host_dsh
):
    play(dsh_env, "success")
    run = go(tmp_path, dsh_settings, worktree)
    assert run.state == COMPLETED, (run.state, run.error)
    assert FAKE_KEY not in json.dumps(dsh_env.calls())
    assert FAKE_KEY not in json.dumps(exec_log(dsh_env))
    assert FAKE_KEY not in json.dumps(read_trace(tmp_path / "trace.jsonl"), default=str)
    assert FAKE_KEY not in str(run.result_text) and FAKE_KEY not in str(run.error)


def test_the_auth_error_stream_fails_the_run_with_its_message(
    dsh_settings, dsh_env, tmp_path, worktree, proxy, no_host_dsh
):
    play(dsh_env, "error", exit_code=1)
    run = go(tmp_path, dsh_settings, worktree)
    assert run.state == FAILED
    assert "authentication fails" in str(run.error).lower(), run.error


def test_the_verify_container_keeps_the_verify_image_and_no_role(
    dsh_settings, dsh_env, tmp_path, worktree, proxy, no_host_dsh
):
    play(dsh_env, "success")
    run = go(tmp_path, dsh_settings, worktree)
    assert run.state == COMPLETED, (run.state, run.error)
    (verify,) = dsh_env.named_runs("subagent-verify-")
    assert verify["parsed"]["image"] == TAG
    assert verify["parsed"]["other"]["network"] == "none"
    env = env_of(verify) if verify["parsed"]["env"] else {}
    assert not ROLE_NAMES & set(env)


def test_an_unlocked_dsh_image_is_refused_before_any_container_starts(
    make_lane_settings, dsh_env, tmp_path, worktree, proxy, no_host_dsh
):
    lock = tmp_path / "vm_images.lock"
    data = json.loads(lock.read_text())
    data.pop(DSH_TAG)
    lock.write_text(json.dumps(data))
    play(dsh_env, "success")
    run = go(tmp_path, make_lane_settings(provider=dsh_table()), worktree)
    assert run.state == FAILED
    assert "image_unlocked" in str(run.error), run.error
    assert dsh_env.worker_runs() == []
    assert proxy.calls == []
    assert dsh_env.resources() == {"networks": [], "volumes": [], "containers": []}
    assert no_host_dsh == []


def test_a_claude_lane_beside_it_keeps_the_p3_proxy_options(
    make_lane_settings, dsh_env, tmp_path, worktree, proxy
):
    """The x-api-key slot header is the dsh lane's only: a claude container lane is unchanged."""
    from subagent import container_driver as cd
    from tests.p3_driver.conftest import container_provider

    dsh_env.scenario(execute=True)
    run = go(tmp_path, make_lane_settings(provider=container_provider()), worktree,
             verification="test -f src/new.py")
    assert run.state == COMPLETED, (run.state, run.error)
    (pcall,) = proxy.calls
    assert pcall["kwargs"] == cd.PROXY_CAPS
