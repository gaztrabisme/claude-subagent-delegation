"""state_allow5 acceptance tests: no path below a report file."""

from __future__ import annotations

from pathlib import Path

import pytest

from subagent.guard.classify import ALLOW, DENY, classify, classify_bash
from subagent.runs import Registry
from tests.conftest import make_settings

REVIEW_ALLOW = [
    ".subagent/review/result.json",
    ".subagent/review/tests_result.json",
    ".subagent/review/goal_result.json",
]
# (role, report file, path below it)
BELOW = [
    ("delegate", ".subagent/result.json", ".subagent/result.json/x"),
    ("delegate", ".subagent/test_change_request.md", ".subagent/test_change_request.md/y/z"),
    ("reviewer", ".subagent/review/result.json", ".subagent/review/result.json/x"),
]


def _build(tmp_path: Path, role: str):
    ws = tmp_path / "ws"
    (ws / ".subagent" / "review").mkdir(parents=True)
    settings = make_settings(tmp_path, workspace=str(ws), supervisor="off")
    agent = Registry(settings, start_reaper=False).create_agent("se", ws, provider="glm")
    agent.grant_report_files()  # TCR-SA-3: the delegate path grants its two report files explicitly
    if role == "reviewer":
        agent.guard_context.update({"protected": [], "state_allow": list(REVIEW_ALLOW)})
    return ws, agent.guard_context


def _prepare(ws: Path, report: str, present: bool) -> None:
    if present:
        (ws / report).write_text("{}", encoding="utf-8")


@pytest.mark.parametrize("present", [False, True], ids=["absent", "present"])
@pytest.mark.parametrize("role,report,below", BELOW)
def test_se1_write_below_report_file_is_denied(tmp_path, role, report, below, present) -> None:
    """SE1: a Write to a path below a report file is DENY, report file absent or present."""
    ws, ctx = _build(tmp_path, role)
    _prepare(ws, report, present)
    for path in (str(ws / below), below):
        v = classify("Write", {"file_path": path, "content": "x"}, ws, ws, context=ctx)
        assert v.action == DENY, (path, v.reason)
        v = classify("Edit", {"file_path": path, "old_string": "a", "new_string": "b"},
                     ws, ws, context=ctx)
        assert v.action == DENY, (path, v.reason)


@pytest.mark.parametrize("present", [False, True], ids=["absent", "present"])
@pytest.mark.parametrize("role,report,below", BELOW)
def test_se2_bash_write_below_report_file_is_not_allowed(tmp_path, role, report, below, present) -> None:
    """SE2: a bash redirect, tee or mkdir -p below a report file is never ALLOW."""
    ws, ctx = _build(tmp_path, role)
    _prepare(ws, report, present)
    for cmd in (f"printf x > {below}", f"echo x >> {below}", f"printf x | tee {below}",
                f"mkdir -p {below}", f"touch {below}"):
        v = classify_bash(cmd, ws, cwd=ws, context=ctx)
        assert v.action != ALLOW, (cmd, v.reason)


@pytest.mark.parametrize("present", [False, True], ids=["absent", "present"])
def test_se3_delegate_report_files_still_allowed(tmp_path, present: bool) -> None:
    """SE3 (regression, green expected): the delegate worker may Write both report files directly."""
    ws, ctx = _build(tmp_path, "delegate")
    for rel in (".subagent/result.json", ".subagent/test_change_request.md"):
        _prepare(ws, rel, present)
        v = classify("Write", {"file_path": str(ws / rel), "content": "x"}, ws, ws, context=ctx)
        assert v.action == ALLOW, (rel, v.reason)


@pytest.mark.parametrize("present", [False, True], ids=["absent", "present"])
@pytest.mark.parametrize("rel", REVIEW_ALLOW)
def test_se3_reviewer_files_still_allowed(tmp_path, rel: str, present: bool) -> None:
    """SE3 (regression, green expected): the reviewer may Write its review files directly."""
    ws, ctx = _build(tmp_path, "reviewer")
    _prepare(ws, rel, present)
    v = classify("Write", {"file_path": str(ws / rel), "content": "x"}, ws, ws, context=ctx)
    assert v.action == ALLOW, (rel, v.reason)
