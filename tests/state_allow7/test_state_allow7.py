"""state_allow7 acceptance tests: `..` after a symlink, and the default grant must not fail open."""

from __future__ import annotations

import asyncio
import os
from pathlib import Path
from types import SimpleNamespace

import pytest

from subagent import mcp_server
from subagent.guard.classify import ALLOW, DENY, classify
from subagent.loop.loop import Worker, _new_loop_agent_id
from subagent.runs import Registry
from tests.conftest import make_settings

FILES = ("result.json", "test_change_request.md")
TOOLS = ("Write", "Edit")
SHAPES = ("link", "sub")
TARGETS = ("outside", "other_dir", "state_dir", "ws_root")
GOAL_BLOCK = 'Execute plan "Caller plan" (plan.md). Goal rows:\n1 exists: `test -f marker.txt`'


def _tree(tmp_path: Path):
    ws = tmp_path / "ws"
    (ws / ".subagent").mkdir(parents=True)
    (ws / "other").mkdir()
    (tmp_path / "outside").mkdir()
    ctx = {"protected": [], "state_allow": [str(ws / ".subagent" / name) for name in FILES]}
    return ws, ctx


def _target(tmp_path: Path, ws: Path, kind: str) -> Path:
    return {"outside": tmp_path / "outside", "other_dir": ws / "other",
            "state_dir": ws / ".subagent", "ws_root": ws}[kind]


def _classify(tool: str, ws: Path, ctx: dict, path: str):
    key = "file_path"
    payload = {key: path, "content": "x"} if tool == "Write" else {
        key: path, "old_string": "a", "new_string": "b"}
    return classify(tool, payload, ws, ws, context=ctx)


# ---- (a) Gemini's exact strings -----------------------------------------------------------------


@pytest.mark.parametrize("tool", TOOLS)
@pytest.mark.parametrize("name", FILES)
@pytest.mark.parametrize("target_kind", TARGETS)
@pytest.mark.parametrize("shape", SHAPES)
def test_sa7_dotdot_after_a_real_symlink_is_denied_absolute_and_relative(
    tmp_path, shape: str, target_kind: str, name: str, tool: str,
) -> None:
    """`<ws>/link/../.subagent/<f>` and `.subagent/sub/../<f>` are DENY, whatever the link points at.

    The link is real. Lexically both normalise to the allowlisted report file; the OS follows the link
    first. Inside targets (another workspace dir, `.subagent`, the workspace root) are denied too: a `..`
    after a symlink component is never accepted as a report-file name."""
    ws, ctx = _tree(tmp_path)
    dest = _target(tmp_path, ws, target_kind)
    if shape == "link":
        os.symlink(dest, ws / "link")
        rel = f"link/../.subagent/{name}"
    else:
        os.symlink(dest, ws / ".subagent" / "sub")
        rel = f".subagent/sub/../{name}"
    for path in (str(ws / rel), rel):
        verdict = _classify(tool, ws, ctx, path)
        assert verdict.action == DENY, (shape, target_kind, tool, path, verdict.action, verdict.reason)


def test_sa7_plain_report_files_still_allowed(tmp_path) -> None:
    """Regression (green expected): the exact grant paths stay ALLOW for Write and Edit."""
    ws, ctx = _tree(tmp_path)
    for tool in TOOLS:
        for name in FILES:
            assert _classify(tool, ws, ctx, str(ws / ".subagent" / name)).action == ALLOW, (tool, name)


# ---- (b) the default grant is delegate-only ---------------------------------------------------------


def _providers():
    from tests.test_lane_status import _fake_claude_provider

    return {"glm": _fake_claude_provider(model="glm-test")}


def _registry(tmp_path, monkeypatch):
    monkeypatch.setenv("GLM_API_KEY", "test-glm-key")
    (tmp_path / "ws").mkdir(exist_ok=True)
    settings = make_settings(tmp_path, providers=_providers(), default_provider="glm",
                             workspace=str(tmp_path / "ws"), supervisor="off")
    return settings, Registry(settings, start_reaper=False), tmp_path / "ws"


def _grant(agent) -> list:
    return list(agent.guard_context.get("state_allow") or [])


def test_sa7_a_bare_create_agent_gets_no_grant(tmp_path, monkeypatch) -> None:
    """Any agent created through the Registry with no explicit grant (an unknown or future role) has none."""
    _, reg, ws = _registry(tmp_path, monkeypatch)
    try:
        assert _grant(reg.create_agent("any", ws, provider="glm")) == []
    finally:
        reg.shutdown()


def test_sa7_a_goal_agent_gets_no_grant_at_creation(tmp_path, monkeypatch) -> None:
    """A goal agent has no grant the moment it exists, not only after the lock hook runs."""
    from subagent.goal import parse_goal

    _, reg, ws = _registry(tmp_path, monkeypatch)
    goal = parse_goal(GOAL_BLOCK, ws)
    try:
        assert _grant(reg.create_agent("g", ws, provider="glm", goal=goal)) == []
    finally:
        reg.shutdown()


def test_sa7_a_loop_role_agent_id_gets_no_default_grant(tmp_path, monkeypatch) -> None:
    """Loop test writer and reviewers are created with a loop id and then given their own grant; the default is empty."""
    _, reg, ws = _registry(tmp_path, monkeypatch)
    try:
        agent = reg.create_agent(None, ws, provider="glm", fallback="none",
                                 agent_id=_new_loop_agent_id())
        assert _grant(agent) == []
    finally:
        reg.shutdown()


def test_sa7_an_adopted_agent_gets_no_default_grant(tmp_path, monkeypatch) -> None:
    """A resumed (adopted) loop agent starts with no grant; the loop sets its own."""
    settings, reg, ws = _registry(tmp_path, monkeypatch)
    try:
        agent_id = _new_loop_agent_id()
        first = reg.create_agent(None, ws, provider="glm", fallback="none", agent_id=agent_id)
        record = first.info() if hasattr(first, "info") else {}
        first.close("done")
        record = {**record, "agent_id": agent_id, "provider": "glm",
                  "agent_home": str(settings.agent_home(agent_id)), "fallback": "none"}
        adopted = reg.adopt(record, workspace=ws)
        assert _grant(adopted) == []
    finally:
        reg.shutdown()


def test_sa7_the_loop_worker_gets_exactly_its_own_grant(tmp_path, monkeypatch) -> None:
    """Regression (green expected): the loop worker's agent carries the loop report-file grant."""
    settings, reg, ws = _registry(tmp_path, monkeypatch)
    server = SimpleNamespace(registry=reg, settings=settings, supervisor=None)
    try:
        agent = Worker(server, ws, "true")._make_agent("glm", None, "none")
        assert sorted(_grant(agent)) == sorted(
            [".subagent/result.json", ".subagent/test_change_request.md"])
    finally:
        reg.shutdown()


def _captured_delegate(monkeypatch, settings, reg, ws, **kwargs) -> dict:
    """Call the MCP `delegate` tool with Agent.delegate stubbed; return the agent's guard context then."""
    seen: dict = {}

    class _Run:
        run_id, agent_id, state, lane = "r", "a", "completed", "glm"

        def live_view(self, *, detail=False):
            return {"run_id": "r", "agent_id": "a", "state": "completed"}

    def fake_delegate(self, *args, **kw):
        seen["state_allow"] = list(self.guard_context.get("state_allow") or [])
        return _Run()

    monkeypatch.setattr("subagent.runs.Agent.delegate", fake_delegate)
    monkeypatch.setattr("subagent.runs.Agent.wait_ready", lambda self, timeout=None: None)
    monkeypatch.setattr(mcp_server, "settings", settings)
    monkeypatch.setattr(mcp_server, "registry", reg)
    asyncio.run(mcp_server.delegate("task", "true", workspace=str(ws), provider="glm", **kwargs))
    return seen


def test_sa7_the_delegate_tool_worker_gets_the_two_report_files(tmp_path, monkeypatch) -> None:
    """Regression (green expected): the MCP delegate path gives exactly result.json and test_change_request.md."""
    settings, reg, ws = _registry(tmp_path, monkeypatch)
    try:
        seen = _captured_delegate(monkeypatch, settings, reg, ws)
    finally:
        reg.shutdown()
    state = ws / ".subagent"
    assert {Path(p).resolve() for p in seen["state_allow"]} == {
        (state / name).resolve() for name in FILES
    }
    assert len(seen["state_allow"]) == 2


def test_sa7_the_delegate_tool_with_a_goal_gets_no_grant(tmp_path, monkeypatch) -> None:
    """The MCP delegate path with a goal: no grant, from creation through the delegate call."""
    settings, reg, ws = _registry(tmp_path, monkeypatch)
    try:
        seen = _captured_delegate(monkeypatch, settings, reg, ws,
                                  goal=GOAL_BLOCK)
    finally:
        reg.shutdown()
    assert seen["state_allow"] == []
