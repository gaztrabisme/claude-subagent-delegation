"""Fix (c) of wiki/status/speed/RUN-STATUS-DIAGNOSIS.md, locked.

delegate classifies its verification command up front. A command the guard
would not ALLOW (ESCALATE or DENY) is refused at once, naming the classifier's
reason: no agent, no slot, no spawn, no done file. A run whose verification is
blocked after the fact (a registry-level caller, a continue) is recorded with
`verification_blocked: true` and `verification_blocked_reason`, distinct from a
check that ran and failed. Commands the guard already allows are unchanged.
This only tightens.
"""

from __future__ import annotations

import json
import os
import stat
from pathlib import Path

import anyio
import pytest
from mcp.server.mcpserver.exceptions import ToolError

from subagent.guard.classify import ALLOW, classify_verification
from subagent.runs import COMPLETED, COMPLETED_UNVERIFIED, done_file_path

from .test_config import server  # noqa: F401 - fixture


@pytest.fixture
def ws(tmp_path: Path) -> Path:
    path = tmp_path / "ws"
    path.mkdir()
    return path


@pytest.fixture
def outside_script(tmp_path: Path) -> Path:
    """A gate script outside the workspace, like the coordinator's scratchpad."""
    root = tmp_path / "scratch"
    root.mkdir()
    script = root / "gate.sh"
    script.write_text("#!/bin/sh\nexit 0\n")
    script.chmod(script.stat().st_mode | stat.S_IXUSR)
    return script


def _call(server, ws: Path, verification: str, **kwargs):  # noqa: F811
    async def go():
        return await server.delegate(
            task="do it", verification=verification, workspace=str(ws),
            provider="glm", fallback="none", wait_seconds=5, **kwargs,
        )

    return anyio.run(go)


def _done_files(server) -> list[Path]:  # noqa: F811
    done = Path(server.settings.session_root) / "done"
    return sorted(done.glob("*.json")) if done.is_dir() else []


def _assert_nothing_started(server) -> None:  # noqa: F811
    assert server.created == []
    assert server.spawned == []
    assert server.registry.agents() == []
    assert _done_files(server) == []


def _refused(server, ws, verification):  # noqa: F811
    """Return the refusal text; `delegate` either raises ToolError or returns rejected."""
    try:
        out = _call(server, ws, verification)
    except ToolError as exc:
        return str(exc)
    assert out.get("state") == "rejected", out
    return out["error"]


# --- refusal at delegate time ---------------------------------------------------


def test_script_outside_the_workspace_is_refused(server, ws, outside_script):  # noqa: F811
    cmd = f"python3 {outside_script}"
    verdict = classify_verification(cmd, ws)
    assert verdict.action != ALLOW  # the premise: the guard blocks this
    text = _refused(server, ws, cmd)
    assert verdict.reason in text
    assert "verification" in text.lower()
    _assert_nothing_started(server)


def test_bare_script_path_is_refused(server, ws, outside_script):  # noqa: F811
    verdict = classify_verification(str(outside_script), ws)
    assert verdict.action != ALLOW
    text = _refused(server, ws, str(outside_script))
    assert verdict.reason in text
    _assert_nothing_started(server)


def test_bare_unlisted_script_in_the_workspace_is_refused(server, ws):  # noqa: F811
    script = ws / "check.sh"
    script.write_text("#!/bin/sh\nexit 0\n")
    script.chmod(0o755)
    cmd = "./check.sh"
    verdict = classify_verification(cmd, ws)
    if verdict.action == ALLOW:
        pytest.skip("guard allows this form; nothing to refuse")
    assert verdict.reason in _refused(server, ws, cmd)
    _assert_nothing_started(server)


def test_a_denied_command_is_refused_too(server, ws):  # noqa: F811
    verdict = classify_verification("sudo pytest", ws)
    assert verdict.action != ALLOW
    assert verdict.reason in _refused(server, ws, "sudo pytest")
    _assert_nothing_started(server)


def test_refusal_uses_no_slot(server, ws, outside_script):  # noqa: F811
    """A refused call does not count against max_agents: many refusals, then a run works."""
    limit = server.settings.max_agents
    for _ in range(limit + 2):
        _refused(server, ws, f"python3 {outside_script}")
    _assert_nothing_started(server)
    (ws / "ok.txt").write_text("x")
    out = _call(server, ws, "test -s ok.txt")
    assert out["state"] == COMPLETED


# --- ALLOW cases unchanged ------------------------------------------------------


@pytest.mark.parametrize("cmd", ["test -s ok.txt", "true", "test -s ok.txt && ls"])
def test_allowed_commands_run_as_before(server, ws, cmd):  # noqa: F811
    (ws / "ok.txt").write_text("x")
    assert classify_verification(cmd, ws).action == ALLOW
    out = _call(server, ws, cmd)
    assert out["state"] == COMPLETED
    assert out["verification"]["passed"] is True
    assert not out.get("verification_blocked")
    assert len(server.spawned) == 1


def test_a_failing_allowed_check_is_failed_not_blocked(server, ws):  # noqa: F811
    out = _call(server, ws, "test -s missing.txt")
    assert out["state"] == COMPLETED_UNVERIFIED
    assert out["verification"]["passed"] is False
    assert not out.get("verification_blocked")
    assert "verification_blocked_reason" not in out


# --- the after-the-fact flag ----------------------------------------------------


def _run_through_registry(server, ws: Path, verification: str):  # noqa: F811
    """Skip the delegate-time refusal: the registry path still runs verification."""
    agent = server.registry.create_agent(
        name="t", workspace=ws, provider="glm", fallback="none"
    )
    assert agent.wait_ready(60.0) is None
    run = agent.delegate("do it", verification)
    assert run.done.wait(30)
    return run


def test_blocked_verification_is_flagged_on_the_run_record(server, ws, outside_script):  # noqa: F811
    cmd = f"python3 {outside_script}"
    reason = classify_verification(cmd, ws).reason
    run = _run_through_registry(server, ws, cmd)
    assert run.state == COMPLETED_UNVERIFIED
    detail = run.detail()
    assert detail["verification_blocked"] is True
    assert reason in detail["verification_blocked_reason"]
    assert detail["verification"]["passed"] is False
    done = json.loads(done_file_path(server.settings.session_root, run.run_id).read_text())
    assert done["verification_blocked"] is True
    assert reason in done["verification_blocked_reason"]


def test_a_check_that_ran_and_failed_is_not_flagged_blocked(server, ws):  # noqa: F811
    run = _run_through_registry(server, ws, "test -s missing.txt")
    detail = run.detail()
    assert detail["state"] == COMPLETED_UNVERIFIED
    assert detail["verification"]["exit_code"] == 1
    assert not detail.get("verification_blocked")
    assert "verification_blocked_reason" not in detail


def test_a_passing_check_is_not_flagged_blocked(server, ws):  # noqa: F811
    run = _run_through_registry(server, ws, "true")
    assert run.state == COMPLETED
    assert not run.detail().get("verification_blocked")
    assert os.path.exists(done_file_path(server.settings.session_root, run.run_id))
