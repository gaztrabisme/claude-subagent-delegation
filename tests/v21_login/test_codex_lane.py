"""The contained codex lane: harness shape, dispatch through the fake container, refusal rules.

- the worker gets the C1 setup: a base URL at the slot gateway and the per-slot placeholder key,
  no auth.json, no mount, no host path, and no token in argv or env;
- the route handed to the slot proxy is the codex-login route;
- a codex provider runs contained only with an explicit `isolation = "container"`; the default
  and `isolation = "host"` stay refused (CG-1);
- a leak scan over every file the run wrote (trace, session root, workspace) finds no token.
"""

from __future__ import annotations

import json

import pytest

from subagent import container_driver, login_lanes
from subagent.providers import base
from subagent.runs import COMPLETED, Registry, RegistryError
from subagent.telemetry.trace import Trace
from tests.conftest import make_settings
from tests.p2_isolation.conftest import GOOD, TAG
from tests.v21_login.conftest import (
    FAKE_ACCESS,
    FAKE_ACCOUNT,
    FAKE_REFRESH,
    all_text_under,
    wait,
)

CODEX_DIGEST = "sha256:" + "d" * 64
LANE = "cx"

CODEX_STDOUT = "\n".join(json.dumps(e) for e in [
    {"type": "thread.started", "thread_id": "th-1"},
    {"type": "item.completed", "item": {"type": "command_execution", "command": "echo ok"}},
    {"type": "item.completed", "item": {"type": "agent_message", "text": "done"}},
    {"type": "turn.completed", "usage": {"input_tokens": 10, "output_tokens": 5}},
]) + "\n"


def codex_provider(**over):
    table = {
        "driver": "codex",
        "model": "gpt-x",
        "isolation": "container",
        "binary": "/nonexistent/host-codex",
        "pricing": {"kind": "flat_plan"},
    }
    table.update(over)
    return table


def _cfg(tmp_path, **over):
    settings = make_settings(tmp_path, providers={LANE: codex_provider(**over)})
    return settings.providers[LANE]


@pytest.fixture
def codex_lane(tmp_path, lane_env, make_lane_settings, codex_home):
    lock = tmp_path / "vm_images.lock"
    lock.write_text(json.dumps({TAG: GOOD, login_lanes.CODEX_IMAGE: CODEX_DIGEST}))
    lane_env.add_image(login_lanes.CODEX_IMAGE, CODEX_DIGEST)
    lane_env.scenario(execute=False, run_stdout=CODEX_STDOUT)
    return make_lane_settings(provider=None, providers={LANE: codex_provider()})


# ---- harness ------------------------------------------------------------------------------


def test_harness_shape(tmp_path, codex_home):
    cfg = _cfg(tmp_path)
    harness = container_driver.harness_for(cfg)
    assert harness.env_role == "codex"
    assert harness.needs_key is False
    assert harness.proxy is None and harness.mounts is None
    argv = harness.argv(cfg, None, "say ok", "gpt-x")
    env = harness.env(cfg, None)
    joined = " ".join(argv) + " " + json.dumps(env)
    for secret in (FAKE_ACCESS, FAKE_ACCOUNT, FAKE_REFRESH, "auth.json", str(codex_home)):
        assert secret not in joined
    assert argv[0] == "subagent-codex"
    assert "exec" in argv and "--json" in argv and argv[-1] == "say ok"
    assert set(env) <= {"PATH", "HOME", "LANG", "TERM"}
    assert env["HOME"].startswith("/tmp/")
    assert harness.image(cfg, None) == login_lanes.CODEX_IMAGE
    route = harness.route(cfg)
    assert route.upstream_base == "https://chatgpt.com"
    assert route.header_provider is not None


def test_codex_env_role_names_are_not_credentials():
    from subagent import vm

    url_name, token_name = vm.ENV_ROLES["codex"]
    assert url_name == "SUBAGENT_CODEX_BASE_URL"
    assert token_name == "SUBAGENT_CODEX_KEY"


def test_parse_events_translates_and_fails_honestly():
    from subagent.vm import RunResult

    events = login_lanes.codex_parse_events(RunResult(0, CODEX_STDOUT, "", False, "c"))
    assert events[-1]["type"] == "result" and events[-1]["is_error"] is False
    cut = login_lanes.codex_parse_events(RunResult(1, CODEX_STDOUT.split("\n")[0], "boom", False, "c"))
    assert cut[-1]["type"] == "result" and cut[-1]["is_error"] is True
    late = login_lanes.codex_parse_events(RunResult(None, "", "", True, "c"))
    assert late[-1]["is_error"] is True and "timed out" in late[-1]["error"]


# ---- dispatch -----------------------------------------------------------------------------


def test_a_contained_codex_run_completes_with_no_token_anywhere(
        tmp_path, lane_env, codex_lane, proxy, worktree):
    reg = Registry(codex_lane, start_reaper=False, trace=Trace(tmp_path / "trace.jsonl"))
    try:
        agent = reg.create_agent("cx", worktree, provider=LANE, fallback="none")
        run = wait(agent.delegate("say ok", "true"))
    finally:
        reg.shutdown()
    assert run.state == COMPLETED, (run.state, run.error)

    [call] = proxy.calls
    [route] = call["routes"]
    assert route.upstream_base == "https://chatgpt.com"
    assert [p for _, p, _ in route.allow] == [r"/backend-api/codex/responses"]

    [worker] = lane_env.worker_runs()
    parsed = worker["parsed"]
    env = dict(item.split("=", 1) for item in parsed["env"])
    assert parsed["image"] == login_lanes.CODEX_IMAGE
    assert env["SUBAGENT_CODEX_KEY"] == call["token"], "the placeholder key is the slot token"
    assert env["SUBAGENT_CODEX_BASE_URL"].startswith("http://")
    assert parsed["mounts"] == []
    assert [v.split(":")[1] for v in parsed["volumes"]] == ["/workspace"]
    everything = json.dumps(lane_env.calls()) + all_text_under(tmp_path)
    for secret in (FAKE_ACCESS, FAKE_ACCOUNT, FAKE_REFRESH):
        assert secret not in everything, "a codex credential reached a container or a file"


def test_the_container_lane_needs_no_api_key_or_base_url(tmp_path, codex_home):
    cfg = _cfg(tmp_path)
    assert cfg.base_url in (None, "")
    assert cfg.unavailable() is None


# ---- refusal (CG-1 stays for every other shape) --------------------------------------------


@pytest.mark.uncontained_refusal
def test_explicit_container_codex_is_accepted(tmp_path, codex_home):
    assert base.uncontained_refusal("codex"), "the constant itself still names codex"
    cfg = _cfg(tmp_path)
    assert cfg.unavailable() is None
    assert base.lane_refusal(cfg) is None


@pytest.mark.uncontained_refusal
@pytest.mark.parametrize("isolation", ["host", None])
def test_host_or_default_codex_stays_refused(tmp_path, isolation):
    from tests.conftest import KEEP_MISSING_ISOLATION

    table = codex_provider(isolation=isolation)
    if isolation is None:
        table.pop("isolation")
        table[KEEP_MISSING_ISOLATION] = True
    settings = make_settings(tmp_path, providers={LANE: table},
                             _keep_missing_isolation=isolation is None)
    cfg = settings.providers[LANE]
    assert cfg.unavailable() and "container" in cfg.unavailable()
    reg = Registry(settings, start_reaper=False)
    try:
        with pytest.raises(RegistryError):
            reg.create_agent("t", tmp_path, provider=LANE, fallback="none")
    finally:
        reg.shutdown()


@pytest.mark.uncontained_refusal
def test_grok_stays_refused_even_when_contained(tmp_path):
    from subagent import config

    with pytest.raises(config.ConfigError):
        make_settings(tmp_path, providers={
            "g": {"driver": "grok", "isolation": "container", "binary": "/nonexistent/grok"}})


def test_verification_output_is_redacted(tmp_path, lane_env, codex_lane, proxy, worktree):
    from tests.v21_login.conftest import FAKE_GOOGLE_REFRESH

    lane_env.scenario(run_stdout=CODEX_STDOUT + f"leaked {FAKE_GOOGLE_REFRESH}\n")
    reg = Registry(codex_lane, start_reaper=False, trace=Trace(tmp_path / "trace.jsonl"))
    try:
        agent = reg.create_agent("cx", worktree, provider=LANE, fallback="none")
        run = wait(agent.delegate("say ok", "true"))
    finally:
        reg.shutdown()
    assert run.verification_result is not None
    assert FAKE_GOOGLE_REFRESH not in run.verification_result.output
    assert "[REDACTED]" in run.verification_result.output
