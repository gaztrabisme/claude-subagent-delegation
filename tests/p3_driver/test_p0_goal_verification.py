"""Container goals must be checked on the isolated volume, before copy-out."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from subagent.goal import parse_goal
from subagent.report import _delegation_row, _run_roles, _run_row
from subagent.runs import COMPLETED, COMPLETED_UNVERIFIED, Registry
from subagent.telemetry.cost import read_traces
from subagent.telemetry.trace import Trace
from tests.test_trace_schema import problems

from .conftest import LANE, NODE_TAG, container_provider, read_trace, wait

HEADER = 'Execute plan "Create module" (PLAN.md). Goal rows:\n'
PRIMARY = "test -f src/new.py"


@pytest.fixture
def registry(make_lane_settings, worktree, tmp_path):
    settings = make_lane_settings(
        provider=container_provider(verify_image=NODE_TAG),
        vm={"package_worktrees": [str(worktree)]},
    )
    reg = Registry.from_settings(settings, start_reaper=False, trace=Trace(tmp_path / "trace.jsonl"))
    try:
        yield reg
    finally:
        reg.shutdown()


@pytest.fixture
def server(registry, monkeypatch):
    from subagent import mcp_server

    monkeypatch.setattr(mcp_server, "settings", registry.settings)
    monkeypatch.setattr(mcp_server, "registry", registry)
    monkeypatch.setattr("subagent.goal_runtime.run_verification", lambda *a, **kw: pytest.fail("host"))
    return mcp_server


def _assert_evidence(server, result, verified):
    done = json.loads(Path(result["done_file"]).read_text())
    again = asyncio.run(server.await_run(result["run_id"], wait_seconds=0))
    for key in ("verified", "state", "verification", "cost", "applied_files", "refused_files", "uat"):
        assert done.get(key) == again.get(key) == result.get(key)
    assert result["verified"] is verified
    assert "src/new.py" in result["applied_files"]
    assert ("Done and verified" in result["hint"]) is verified
    (record,) = [r for r in read_trace(server.registry.trace.path) if r["kind"] == "run"]
    assert problems(record) == []
    assert record["extra"]["verified"] is verified
    assert record["verification_passed"] is result["verification"]["passed"]
    assert record.get("uat") == result.get("uat")
    assert record["cost"] == result["cost"]
    assert record["state"] == result["state"]
    assert _run_row(record, None, None, {})["verification_passed"] is verified
    assert read_traces([server.registry.trace.path])[0]["verification_passed"] is verified
    return record


def test_mcp_failed_goal_overrides_passing_primary(server, worktree, lane_env):
    result = asyncio.run(server.delegate(
        "create module", PRIMARY, workspace=str(worktree), provider=LANE,
        goal=HEADER + "1 content: `cat src/new.py`\n2 required: `test -f src/missing.py`",
        wait_seconds=25,
    ))
    assert result["state"] == COMPLETED_UNVERIFIED, result
    assert result["verification"]["passed"] is True
    assert [row["passed"] for row in result["uat"]] == [True, False]
    assert result["uat"][0]["output_tail"] == "VALUE = 42"
    record = _assert_evidence(server, result, False)
    assert record["end_status"] != "ACCEPTED"
    calls = lane_env.named_runs("subagent-verify-")
    assert len(calls) == 3
    assert all(c["parsed"]["image"] == NODE_TAG for c in calls)
    assert all(c["parsed"]["other"]["network"] == "none" for c in calls)


@pytest.mark.parametrize(("check", "goal", "verified"), [
    (PRIMARY, None, True),
    ("true", None, False),
    ("true", HEADER + "1 change: `test -f src/new.py`", True),
])
def test_completed_turn_verification_evidence(server, worktree, check, goal, verified):
    result = asyncio.run(server.delegate(
        "create module", check, workspace=str(worktree), provider=LANE,
        goal=goal, wait_seconds=25,
    ))
    assert result["state"] == COMPLETED
    _assert_evidence(server, result, verified)


@pytest.mark.parametrize(("primary", "goal"), [
    (PRIMARY, HEADER + "1 pending: The module is usable."),
    ("test -f src/missing.py", None),
])
def test_unverified_mcp_result_and_report_agree(server, worktree, primary, goal):
    result = asyncio.run(server.delegate(
        "create module", primary, workspace=str(worktree), provider=LANE,
        goal=goal, wait_seconds=25,
    ))
    assert result["state"] == COMPLETED_UNVERIFIED
    _assert_evidence(server, result, False)


@pytest.mark.parametrize(("check", "expected"), [
    ("The module is usable.", None),
    ("`test -f $(echo nope)`", False),
    ("`true`", False),
])
def test_unreviewed_or_blocked_goal_is_not_a_pass(registry, worktree, lane_env, check, expected):
    goal = parse_goal(HEADER + f"1 extra: {check}", worktree)
    agent = registry.create_agent("p3", worktree, provider=LANE, goal=goal)
    run = wait(agent.delegate("create module", PRIMARY))
    assert run.state == COMPLETED_UNVERIFIED, run.error
    assert run.uat[0]["passed"] is expected
    assert len(lane_env.named_runs("subagent-verify-")) == 1


def test_goal_file_restored_before_checks_and_never_copied_back(
    registry, worktree, lane_env, tmp_path,
):
    path = worktree / "README.md"
    original = HEADER + "1 caller: `grep caller README.md`"
    path.write_text(original)
    script = tmp_path / "replace.sh"
    script.write_text("echo replacement > README.md\necho ok > src/new.py\n")
    lane_env.scenario(claude_script=str(script))
    agent = registry.create_agent("p3", worktree, provider=LANE, goal=parse_goal(path.name, worktree))
    run = wait(agent.delegate("create module", PRIMARY))
    assert run.state == COMPLETED, run.error
    assert run.uat[0]["passed"] is True
    assert "caller" in run.uat[0]["output_tail"]
    assert path.read_text() == original


def test_continue_can_explicitly_skip_verification(registry, worktree, lane_env):
    agent = registry.create_agent("p3", worktree, provider=LANE)
    assert wait(agent.delegate("create module", PRIMARY)).state == COMPLETED
    skipped = wait(agent.follow_up("final remarks", verification=""))
    assert skipped.state == COMPLETED_UNVERIFIED, skipped.error
    assert len(lane_env.named_runs("subagent-verify-")) == 1


def test_refused_source_change_cannot_be_verified(server, worktree, lane_env, tmp_path):
    script = tmp_path / "worker.sh"
    script.write_text("echo ok > src/new.py\necho changed > AGENTS.md\n")
    lane_env.scenario(claude_script=str(script))
    result = asyncio.run(server.delegate(
        "create module", "test -f AGENTS.md", workspace=str(worktree), provider=LANE,
        wait_seconds=25,
    ))
    assert result["verification"]["passed"] is True
    assert "AGENTS.md" in result["refused_files"]
    assert not (worktree / "AGENTS.md").exists()
    assert result["state"] == COMPLETED_UNVERIFIED
    _assert_evidence(server, result, False)


@pytest.mark.parametrize(("primary", "row", "status", "verified"), [
    (PRIMARY, "`test -f src/new.py`", "done", True),
    (PRIMARY, "`test -f src/missing.py`", "completed_unverified", False),
    (PRIMARY, "The module is usable.", "completed_unverified", False),
    ("test -f src/missing.py", None, "tests_failed", False),
    ("true", None, "done", False),
    ("true", "`test -f src/new.py`", "done", True),
])
def test_cli_uses_isolated_checks_and_reports_evidence(
    registry, worktree, monkeypatch, tmp_path, primary, row, status, verified,
):
    from subagent.cli import _parser
    from subagent.loop import loop

    server = SimpleNamespace(
        settings=registry.settings, registry=registry,
        supervisor=SimpleNamespace(pop_denials=lambda _: []),
    )
    plan = tmp_path / "PLAN.md"
    plan.write_text("create module")
    raw = ["run", "--plan", str(plan), "--provider", LANE, "--verification", primary]
    if row:
        raw += ["--goal", HEADER + "1 required: " + row]
    args = _parser().parse_args(raw)
    monkeypatch.setattr(loop, "evaluate_goal", lambda *a, **kw: pytest.fail("host check"))
    monkeypatch.setattr(loop, "open_live_view", lambda *a, **kw: None)
    result, code = loop.cmd_run(worktree, server, args, raw)
    assert result["status"] == status, result
    assert code == {"done": 0, "completed_unverified": 1, "tests_failed": 2}[status]
    assert result["verified"] is verified
    records = read_trace(registry.trace.path)
    (run,) = [r for r in records if r["kind"] == "run"]
    (delegation,) = [r for r in records if r["kind"] == "delegation"]
    assert run["extra"]["verified"] is delegation["verified_pass"] is verified
    assert run.get("uat") == delegation.get("uat") == result.get("uat")
    row = _run_row(run, None, None, {})
    assert row["verification_passed"] is verified
    assert _delegation_row(delegation, None)["verified_pass"] is verified
    builder = _run_roles([row], [delegation])["builder"]
    assert builder["verified_passed"] == int(verified)
