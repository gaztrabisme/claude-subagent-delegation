"""state_allow4 acceptance tests: link/.. report paths and which roles get the grant."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest

from subagent.guard.classify import ALLOW, DENY, classify
from subagent.mcp_server import _goal_guard_hooks
from subagent.runs import Registry
from tests.conftest import make_settings

REPORTS = ("result.json", "test_change_request.md")


@pytest.fixture()
def env(tmp_path: Path):
    ws = tmp_path / "ws"
    (ws / ".subagent").mkdir(parents=True)
    settings = make_settings(tmp_path, workspace=str(ws), supervisor="off")
    registry = Registry(settings, start_reaper=False)
    return ws, registry, settings, tmp_path


def _agent(env):
    ws, registry, _s, _t = env
    agent = registry.create_agent("sd", ws, provider="glm")
    agent.grant_report_files()  # TCR-SA-3: the delegate path grants its two report files explicitly
    return agent


def _write(ws: Path, ctx: dict, path: str):
    return classify("Write", {"file_path": path, "content": "x"}, ws, ws, context=ctx)


@pytest.mark.parametrize("name", REPORTS)
def test_sd1_link_dotdot_into_state_dir_is_denied(env, name: str) -> None:
    """SD1: Write to <ws>/link/../.subagent/<report> with link -> /outside/a/b is denied (absolute and relative)."""
    ws, _r, _s, tmp = env
    target = tmp / "outside" / "a" / "b"
    target.mkdir(parents=True)
    (tmp / "outside" / "a" / ".subagent").mkdir()
    (ws / "link").symlink_to(target, target_is_directory=True)
    ctx = _agent(env).guard_context
    for path in (str(ws / "link" / ".." / ".subagent" / name), f"link/../.subagent/{name}"):
        v = _write(ws, ctx, path)
        assert v.action == DENY, (path, v.reason)


@pytest.mark.parametrize("name", REPORTS)
def test_sd1b_symlinked_sub_dotdot_report_is_denied(env, name: str) -> None:
    """SD1b: Write to <ws>/.subagent/sub/../<report> with sub a symlink to a directory outside is denied."""
    ws, _r, _s, tmp = env
    target = tmp / "outside2" / "deep"
    target.mkdir(parents=True)
    (ws / ".subagent" / "sub").symlink_to(target, target_is_directory=True)
    ctx = _agent(env).guard_context
    for path in (str(ws / ".subagent" / "sub" / ".." / name), f".subagent/sub/../{name}"):
        v = _write(ws, ctx, path)
        assert v.action == DENY, (path, v.reason)


def _allows(ws: Path, ctx: dict, name: str) -> bool:
    return _write(ws, ctx, str(ws / ".subagent" / name)).action == ALLOW


def _delegate_tool_context(env) -> dict:
    """The guard context of an agent made by the MCP `delegate` tool (Agent.delegate stubbed to read it)."""
    import asyncio

    from subagent import mcp_server
    from subagent.runs import Agent

    ws, registry, settings, _tmp = env
    seen: dict = {}

    class _Run:
        run_id, agent_id, state, lane = "r", "a", "completed", "glm"

        def live_view(self, *, detail=False):
            return {"run_id": "r", "agent_id": "a", "state": "completed"}

    def fake_delegate(self, *args, **kwargs):
        seen["ctx"] = self.guard_context
        return _Run()

    mp = pytest.MonkeyPatch()
    try:
        mp.setattr(Agent, "delegate", fake_delegate)
        mp.setattr(Agent, "wait_ready", lambda self, timeout=None: None)
        mp.setattr(mcp_server, "settings", settings)
        mp.setattr(mcp_server, "registry", registry)
        asyncio.run(mcp_server.delegate("task", "true", workspace=str(ws), provider="glm"))
    finally:
        mp.undo()
    return seen["ctx"]


def test_sd2_delegate_worker_gets_both_report_files(env) -> None:
    """SD2 (regression, green expected): the delegate worker context allows both report files."""
    ws = env[0]
    ctx = _delegate_tool_context(env)  # TCR-SA-3: through the real MCP delegate path
    assert _allows(ws, ctx, "result.json") and _allows(ws, ctx, "test_change_request.md")


def test_sd2_loop_reviewer_context_does_not_allow_worker_report_files(env) -> None:
    """SD2: the loop reviewer (context as loop.py sets it, review/*.json only) cannot write result.json or test_change_request.md."""
    ws = env[0]
    (ws / ".subagent" / "review").mkdir()
    agent = _agent(env)
    agent.guard_context.update({
        "protected": [],
        "state_allow": [
            ".subagent/review/result.json",
            ".subagent/review/tests_result.json",
            ".subagent/review/goal_result.json",
        ],
    })
    ctx = agent.guard_context
    assert not _allows(ws, ctx, "result.json")
    assert not _allows(ws, ctx, "test_change_request.md")
    assert _write(ws, ctx, str(ws / ".subagent/review/result.json")).action == ALLOW


def test_sd2_test_writer_context_does_not_allow_worker_report_files(env) -> None:
    """SD2: the loop test writer (context as loop.py sets it) cannot write result.json or test_change_request.md."""
    ws = env[0]
    agent = _agent(env)
    agent.guard_context.update({"protected": [], "state_allow": [".subagent/test_writer_result.json"]})
    ctx = agent.guard_context
    assert not _allows(ws, ctx, "result.json")
    assert not _allows(ws, ctx, "test_change_request.md")
    assert _allows(ws, ctx, "test_writer_result.json")


def test_sd2_goal_agent_context_does_not_allow_worker_report_files(env) -> None:
    """SD2: a goal agent (mcp_server._goal_guard_hooks locks only the goal file) cannot write result.json or test_change_request.md; no goal prompt asks for them."""
    ws = env[0]
    goal_file = ws / "GOAL.md"
    goal_file.write_text("goal\n", encoding="utf-8")
    agent = _agent(env)
    agent.goal = SimpleNamespace(path=str(goal_file))
    lock, release = _goal_guard_hooks(agent)
    lock()
    try:
        ctx = agent.guard_context
        assert not _allows(ws, ctx, "result.json")
        assert not _allows(ws, ctx, "test_change_request.md")
    finally:
        release()
