"""A contained agy lane through `Registry`: the worker container, its env, the slot proxy and the
run's result (SPEC section 5). The fake `container` prints the spike streams; no VM, no proxy
socket, no agy, no key leaves the host side."""

from __future__ import annotations

import json
from typing import Any

import pytest

from subagent.runs import COMPLETED, FAILED, Registry
from subagent.telemetry.trace import Trace

from .conftest import (
    AGY_TAG,
    API_KEY_HEADER,
    FAKE_KEY,
    FLASH,
    GATEWAY_URL,
    GEMINI_BASE,
    LANE,
    ROLE_NAMES,
    TAG,
    WORKER_PATH,
    agy_table,
    env_of,
    exec_log,
    play,
    read_trace,
    wait,
)


def go(tmp_path, settings, worktree, verification: str = "true", prompt: str = "do it"):
    reg = Registry(settings, start_reaper=False, trace=Trace(tmp_path / "trace.jsonl"))
    try:
        agent = reg.create_agent("p4c", worktree, provider=LANE)
        run = wait(agent.delegate(prompt, verification))
    finally:
        reg.shutdown()
    return run


@pytest.fixture
def no_host_agy(monkeypatch):
    spawned: list[Any] = []

    def spawn(argv, env, cwd, session):
        spawned.append(argv)
        raise AssertionError(f"host agy spawned: {argv[:3]}")

    monkeypatch.setattr("subagent.providers.antigravity._spawn_antigravity", spawn)
    return spawned


@pytest.fixture
def agy_settings(make_lane_settings, agy_env):
    return make_lane_settings(provider=agy_table())


def test_the_worker_container_runs_the_agy_image_with_the_agy_argv(
    agy_settings, agy_env, tmp_path, worktree, proxy, no_host_agy
):
    play(agy_env, "success")
    run = go(tmp_path, agy_settings, worktree, prompt="review the diff")
    assert run.state == COMPLETED, (run.state, run.error)
    (call,) = agy_env.worker_runs()
    assert call["parsed"]["image"] == AGY_TAG
    assert call["parsed"]["command"] == [
        "subagent-agy", "-p", "review the diff", "--output-format", "stream-json",
        "--dangerously-skip-permissions", "--model", FLASH,
    ]
    argv = call["argv"]
    for flag in ("--read-only", "--tmpfs"):
        assert flag in argv, argv
    assert argv[argv.index("--cap-drop") + 1] == "ALL"
    assert argv[argv.index("--network") + 1] == "subagent-net-1"
    assert no_host_agy == []


def test_the_worker_env_is_the_harness_env_plus_the_gemini_role_only(
    agy_settings, agy_env, tmp_path, worktree, proxy
):
    play(agy_env, "success")
    run = go(tmp_path, agy_settings, worktree)
    assert run.state == COMPLETED, (run.state, run.error)
    env = env_of(agy_env.worker_runs()[0])
    token = proxy.calls[0]["token"]
    assert env["GOOGLE_GEMINI_BASE_URL"] == GATEWAY_URL
    assert env["GEMINI_API_KEY"] == token
    assert token != FAKE_KEY
    assert set(env) == {"GOOGLE_GEMINI_BASE_URL", "GEMINI_API_KEY", "PATH", "HOME", "LANG",
                        "TERM"}
    assert env["PATH"] == WORKER_PATH
    assert env["HOME"].startswith("/tmp/")
    assert not (ROLE_NAMES - {"GOOGLE_GEMINI_BASE_URL", "GEMINI_API_KEY"}) & set(env)


def test_the_slot_proxy_holds_the_gemini_route_and_takes_the_token_in_x_goog_api_key(
    agy_settings, agy_env, tmp_path, worktree, proxy
):
    from subagent import container_driver as cd

    play(agy_env, "success")
    go(tmp_path, agy_settings, worktree)
    (pcall,) = proxy.calls
    assert pcall["kwargs"] == {**cd.PROXY_CAPS, "api_key_header": API_KEY_HEADER}
    (route,) = pcall["routes"]
    assert route.name == "gemini"
    assert route.upstream_base == GEMINI_BASE
    assert route.inject_headers == {API_KEY_HEADER: FAKE_KEY}
    assert len(route.allow) == 1


def test_the_success_stream_becomes_the_runs_result_and_usage(
    agy_settings, agy_env, tmp_path, worktree, proxy
):
    play(agy_env, "success")
    run = go(tmp_path, agy_settings, worktree)
    assert run.state == COMPLETED, (run.state, run.error)
    assert run.result_text.strip() == "ok"
    assert run.usage.input == 9141
    assert run.usage.output == 1


def test_the_upstream_key_reaches_no_container_trace_or_result(
    agy_settings, agy_env, tmp_path, worktree, proxy
):
    play(agy_env, "tool")
    run = go(tmp_path, agy_settings, worktree)
    assert run.state == COMPLETED, (run.state, run.error)
    assert FAKE_KEY not in json.dumps(agy_env.calls())
    assert FAKE_KEY not in json.dumps(exec_log(agy_env))
    assert FAKE_KEY not in json.dumps(read_trace(tmp_path / "trace.jsonl"), default=str)
    assert FAKE_KEY not in str(run.result_text) and FAKE_KEY not in str(run.error)


@pytest.mark.parametrize("name, needle", [
    ("error", "API key not valid"),
    ("quota", "quota"),
])
def test_an_agy_error_stream_fails_the_run_with_its_message(
    agy_settings, agy_env, tmp_path, worktree, proxy, name, needle
):
    play(agy_env, name, exit_code=3)
    run = go(tmp_path, agy_settings, worktree)
    assert run.state == FAILED
    assert needle.lower() in str(run.error).lower(), run.error


def test_the_verify_container_keeps_the_verify_image_and_no_role(
    agy_settings, agy_env, tmp_path, worktree, proxy
):
    play(agy_env, "success")
    run = go(tmp_path, agy_settings, worktree)
    assert run.state == COMPLETED, (run.state, run.error)
    (verify,) = agy_env.named_runs("subagent-verify-")
    assert verify["parsed"]["image"] == TAG
    assert verify["parsed"]["other"]["network"] == "none"
    env = env_of(verify) if verify["parsed"]["env"] else {}
    assert not ROLE_NAMES & set(env)


def test_an_unlocked_agy_image_is_refused_before_any_container_starts(
    make_lane_settings, agy_env, tmp_path, worktree, proxy, no_host_agy
):
    lock = tmp_path / "vm_images.lock"
    data = json.loads(lock.read_text())
    data.pop(AGY_TAG)
    lock.write_text(json.dumps(data))
    play(agy_env, "success")
    run = go(tmp_path, make_lane_settings(provider=agy_table()), worktree)
    assert run.state == FAILED
    assert "image_unlocked" in str(run.error), run.error
    assert agy_env.worker_runs() == []
    assert proxy.calls == []
    assert agy_env.resources() == {"networks": [], "volumes": [], "containers": []}
    assert no_host_agy == []


def test_a_claude_lane_beside_it_keeps_the_p3_proxy_options(
    make_lane_settings, agy_env, tmp_path, worktree, proxy
):
    """The api-key header is the agy lane's only: a claude container lane is unchanged."""
    from subagent import container_driver as cd
    from tests.p3_driver.conftest import container_provider

    agy_env.scenario(execute=True)
    run = go(tmp_path, make_lane_settings(provider=container_provider()), worktree,
             verification="test -f src/new.py")
    assert run.state == COMPLETED, (run.state, run.error)
    (pcall,) = proxy.calls
    assert pcall["kwargs"] == cd.PROXY_CAPS
