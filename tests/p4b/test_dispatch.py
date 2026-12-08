"""`runs._execute_container` goes through `harness_for`; claude stays byte-identical to P3;
a per-provider `worker_image` is gated and used (SPEC sections 4-6)."""

from __future__ import annotations

import json
from typing import Any

import pytest

from subagent.bridge_proxy import Route
from subagent.runs import COMPLETED, FAILED, Registry
from subagent.telemetry.trace import Trace

from .conftest import (
    LANE,
    NODE_DIGEST,
    NODE_TAG,
    ROLE_NAMES,
    TAG,
    UNLOCKED_TAG,
    container_provider,
    env_of,
    exec_log,
    wait,
)

VERIFY_OK = "test -f src/new.py"


def go(tmp_path, settings, worktree, verification: str = VERIFY_OK, prompt: str = "do it"):
    reg = Registry(settings, start_reaper=False, trace=Trace(tmp_path / "trace.jsonl"))
    try:
        agent = reg.create_agent("p4b", worktree, provider=LANE)
        run = wait(agent.delegate(prompt, verification))
    finally:
        reg.shutdown()
    return run


@pytest.fixture
def no_host_claude(monkeypatch):
    spawned: list[Any] = []

    def spawn(argv, env, cwd):
        spawned.append(argv)
        raise AssertionError(f"host claude spawned: {argv[:3]}")

    monkeypatch.setattr("subagent.providers.claude._spawn_claude", spawn)
    return spawned


# --- 1. claude stays byte-identical to P3 ---------------------------------------------


def test_the_claude_worker_container_argv_is_byte_identical_to_p3(
    make_lane_settings, lane_env, tmp_path, worktree, proxy, no_host_claude
):
    settings = make_lane_settings()
    run = go(tmp_path, settings, worktree)
    assert run.state == COMPLETED, (run.state, run.error)
    (call,) = lane_env.worker_runs()
    token = proxy.calls[0]["token"]
    max_turns = str(settings.provider(LANE).max_steps)
    assert call["argv"] == [
        "run", "--rm", "--name", "subagent-run-1", "--network", "subagent-net-1",
        "--cpus", "2", "-m", "4G", "-u", "1000:1000", "--ulimit", "nproc=256:256",
        "--read-only", "--cap-drop", "ALL", "--tmpfs", "/tmp",
        "-v", "subagent-vol-1:/workspace", "-w", "/workspace",
        "-e", "ANTHROPIC_BASE_URL=http://10.77.1.1:8787",
        "-e", f"ANTHROPIC_AUTH_TOKEN={token}",
        "-e", "PATH=/usr/local/bin:/usr/bin:/bin",
        "-e", "HOME=/home/worker",
        "-e", "LANG=C.UTF-8",
        "-e", "TERM=dumb",
        TAG,
        "claude", "-p", "do it", "--output-format", "stream-json", "--verbose",
        "--model", "m1", "--max-turns", max_turns, "--dangerously-skip-permissions",
        "--strict-mcp-config", "--setting-sources", "",
    ]
    assert not (ROLE_NAMES - {"ANTHROPIC_BASE_URL", "ANTHROPIC_AUTH_TOKEN"}) & set(env_of(call))


def test_the_claude_route_and_proxy_caps_are_unchanged(
    make_lane_settings, lane_env, tmp_path, worktree, proxy
):
    from subagent import container_driver as cd

    go(tmp_path, make_lane_settings(), worktree)
    (call,) = proxy.calls
    (route,) = call["routes"]
    assert route.name == "api"
    assert route.upstream_base == "http://upstream.invalid/anthropic"
    assert call["kwargs"] == cd.PROXY_CAPS


def test_the_claude_lane_asks_harness_for_once_with_its_config(
    make_lane_settings, lane_env, tmp_path, worktree, monkeypatch
):
    from subagent import container_driver as cd

    seen: list[str] = []
    real = cd.harness_for

    def spy(cfg):
        seen.append(cfg.name)
        return real(cfg)

    monkeypatch.setattr("subagent.container_driver.harness_for", spy)
    run = go(tmp_path, make_lane_settings(), worktree)
    assert run.state == COMPLETED, (run.state, run.error)
    assert seen == [LANE]


# --- 2. a fake harness proves the dispatch ---------------------------------------------


class FakeHarnessCalls:
    def __init__(self) -> None:
        self.argv: list[dict[str, Any]] = []
        self.env = 0
        self.route = 0
        self.parsed: list[Any] = []
        self.image: list[Any] = []


FAKE_ROUTE = Route(
    name="fake",
    upstream_base="http://upstream.invalid/fake",
    allow=[("POST", r"/v1beta/models/x:streamGenerateContent", {"alt"})],
    inject_headers={"x-goog-api-key": "fake-upstream-key"},
)

FAKE_WORKER = (
    "mkdir -p src && echo 'VALUE = 7' > src/new.py && echo fake-harness-stdout"
)


def fake_harness(calls: FakeHarnessCalls, *, env_role: str = "gemini", image: str = NODE_TAG):
    from subagent.container_driver import Harness

    def argv(cfg, settings, prompt, model, *, resume=None, max_steps=None):
        calls.argv.append({"prompt": prompt, "model": model, "resume": resume,
                           "max_steps": max_steps, "lane": cfg.name})
        return ["sh", "-c", FAKE_WORKER]

    def env(cfg, settings):
        calls.env += 1
        return {"PATH": "/usr/bin:/bin", "HOME": "/tmp/fake-home", "FAKE_HARNESS": "1"}

    def route(cfg):
        calls.route += 1
        return FAKE_ROUTE

    def parse_events(result):
        calls.parsed.append(result)
        return [
            {"type": "system", "subtype": "init", "session_id": "fake-s1"},
            {"type": "result", "subtype": "success", "is_error": False,
             "result": "fake harness done: " + result.stdout.strip(),
             "session_id": "fake-s1", "num_turns": 1,
             "usage": {"input_tokens": 11, "output_tokens": 5}},
        ]

    def image_tag(cfg, vm_config):
        calls.image.append(cfg.name)
        return image

    return Harness(argv=argv, env=env, route=route, env_role=env_role,
                   parse_events=parse_events, image=image_tag)


@pytest.fixture
def faked(monkeypatch):
    calls = FakeHarnessCalls()
    state: dict[str, Any] = {"harness": fake_harness(calls), "cfgs": []}

    def harness_for(cfg):
        state["cfgs"].append(cfg.name)
        return state["harness"]

    monkeypatch.setattr("subagent.container_driver.harness_for", harness_for)
    state["calls"] = calls
    return state


def test_a_fake_harness_drives_the_whole_container_run(
    make_lane_settings, lane_env, tmp_path, worktree, proxy, faked, no_host_claude
):
    run = go(tmp_path, make_lane_settings(), worktree, prompt="review this")
    calls = faked["calls"]
    assert run.state == COMPLETED, (run.state, run.error)
    assert faked["cfgs"] == [LANE]
    # argv: the harness's command is what the container ran.
    assert [c["prompt"] for c in calls.argv] == ["review this"]
    (worker,) = lane_env.worker_runs()
    assert worker["parsed"]["command"] == ["sh", "-c", FAKE_WORKER]
    assert [e["command"][0] for e in exec_log(lane_env)][0] == "sh"
    # image: the harness's image is the worker container's image.
    assert worker["parsed"]["image"] == NODE_TAG
    # env and env_role: the harness env plus the gemini role, and nothing of anthropic.
    env = env_of(worker)
    token = proxy.calls[0]["token"]
    assert env == {
        "GOOGLE_GEMINI_BASE_URL": "http://10.77.1.1:8787",
        "GEMINI_API_KEY": token,
        "PATH": "/usr/bin:/bin",
        "HOME": "/tmp/fake-home",
        "FAKE_HARNESS": "1",
    }
    # route: the harness's route is the one the slot proxy holds.
    (pcall,) = proxy.calls
    assert pcall["routes"] == [FAKE_ROUTE]
    # parse_events: the run's events are the harness's.
    assert len(calls.parsed) == 1
    assert "fake-harness-stdout" in calls.parsed[0].stdout
    assert run.result_text == "fake harness done: fake-harness-stdout"
    assert run.usage.input == 11 and run.usage.output == 5
    assert (worktree / "src" / "new.py").read_text() == "VALUE = 7\n"
    assert no_host_claude == []


def test_the_fake_harness_route_and_env_are_built_once_per_run(
    make_lane_settings, lane_env, tmp_path, worktree, proxy, faked
):
    go(tmp_path, make_lane_settings(), worktree)
    calls = faked["calls"]
    assert calls.route == 1 and calls.env == 1 and len(calls.argv) == 1


def test_the_harness_env_role_reaches_the_backend(
    make_lane_settings, lane_env, tmp_path, worktree, proxy, faked
):
    faked["harness"] = fake_harness(faked["calls"], env_role="deepseek")
    run = go(tmp_path, make_lane_settings(), worktree)
    assert run.state == COMPLETED, (run.state, run.error)
    env = env_of(lane_env.worker_runs()[0])
    assert env["DEEPSEEK_BASE_URL"] == "http://10.77.1.1:8787"
    assert env["DEEPSEEK_API_KEY"] == proxy.calls[0]["token"]
    assert not {"ANTHROPIC_BASE_URL", "ANTHROPIC_AUTH_TOKEN", "GOOGLE_GEMINI_BASE_URL",
                "GEMINI_API_KEY"} & set(env)


def test_a_harness_with_an_unknown_role_fails_the_run_and_starts_no_worker(
    make_lane_settings, lane_env, tmp_path, worktree, proxy, faked, no_host_claude
):
    faked["harness"] = fake_harness(faked["calls"], env_role="openai")
    run = go(tmp_path, make_lane_settings(), worktree)
    assert run.state == FAILED
    assert "env_refused" in str(run.error), run.error
    assert lane_env.worker_runs() == []
    assert not (worktree / "src" / "new.py").exists()
    assert lane_env.resources() == {"networks": [], "volumes": [], "containers": []}
    assert no_host_claude == []


def test_the_verify_container_keeps_its_own_image_and_no_role(
    make_lane_settings, lane_env, tmp_path, worktree, proxy, faked
):
    run = go(tmp_path, make_lane_settings(), worktree)
    assert run.state == COMPLETED, (run.state, run.error)
    (verify,) = lane_env.named_runs("subagent-verify-")
    assert verify["parsed"]["image"] == TAG
    assert verify["parsed"]["other"]["network"] == "none"
    env = env_of(verify) if verify["parsed"]["env"] else {}
    assert not ROLE_NAMES & set(env)


# --- 3. per-provider worker image ------------------------------------------------------


def test_worker_image_is_the_worker_containers_image(
    make_lane_settings, lane_env, tmp_path, worktree, no_host_claude
):
    settings = make_lane_settings(provider=container_provider(worker_image=NODE_TAG))
    run = go(tmp_path, settings, worktree)
    assert run.state == COMPLETED, (run.state, run.error)
    (worker,) = lane_env.worker_runs()
    (verify,) = lane_env.named_runs("subagent-verify-")
    assert worker["parsed"]["image"] == NODE_TAG
    assert verify["parsed"]["image"] == TAG


def _no_slot_resource_was_made(env) -> None:
    made = [c["sub"] for c in env.calls()
            if c["sub"] in ("network create", "volume create", "run", "create", "exec")]
    assert made == [], made


@pytest.mark.parametrize(
    "reason, arrange",
    [
        ("image_unlocked", lambda env, tmp: env.add_image(UNLOCKED_TAG, NODE_DIGEST)),
        ("image_digest_mismatch", lambda env, tmp: env.add_image(NODE_TAG, "sha256:" + "d" * 64)),
        ("image_missing", lambda env, tmp: env.remove_image(NODE_TAG)),
    ],
)
def test_an_unlocked_worker_image_is_refused_before_any_container_starts(
    make_lane_settings, lane_env, tmp_path, worktree, no_host_claude, reason, arrange
):
    arrange(lane_env, tmp_path)
    image = UNLOCKED_TAG if reason == "image_unlocked" else NODE_TAG
    settings = make_lane_settings(provider=container_provider(worker_image=image))
    run = go(tmp_path, settings, worktree)
    assert run.state == FAILED
    assert reason in str(run.error), run.error
    assert lane_env.worker_runs() == []
    assert exec_log(lane_env) == []
    _no_slot_resource_was_made(lane_env)
    assert lane_env.resources() == {"networks": [], "volumes": [], "containers": []}
    assert not (worktree / "src" / "new.py").exists()
    assert no_host_claude == []


def test_the_lock_is_what_decides_not_the_local_store(
    make_lane_settings, lane_env, tmp_path, worktree
):
    """An image present locally with the right digest is still refused when the lock omits it."""
    lane_env.add_image(UNLOCKED_TAG, NODE_DIGEST)
    lock = json.loads((tmp_path / "vm_images.lock").read_text())
    assert UNLOCKED_TAG not in lock
    settings = make_lane_settings(provider=container_provider(worker_image=UNLOCKED_TAG))
    run = go(tmp_path, settings, worktree)
    assert run.state == FAILED and "image_unlocked" in str(run.error)
    assert lane_env.worker_runs() == []


def test_a_harness_image_outside_the_lock_is_refused_before_any_container_starts(
    make_lane_settings, lane_env, tmp_path, worktree, proxy, faked
):
    lane_env.add_image(UNLOCKED_TAG, NODE_DIGEST)
    faked["harness"] = fake_harness(faked["calls"], image=UNLOCKED_TAG)
    run = go(tmp_path, make_lane_settings(), worktree)
    assert run.state == FAILED
    assert "image_unlocked" in str(run.error), run.error
    assert lane_env.worker_runs() == []
    _no_slot_resource_was_made(lane_env)
    assert proxy.calls == []
