"""state_allow2 acceptance tests: symlinked parent, mixed redirects, refs/subagent, hardlink."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from subagent.guard.classify import ALLOW, DENY, classify, classify_bash
from subagent.runs import Registry
from tests.conftest import make_settings


@pytest.fixture()
def env(tmp_path: Path):
    ws = tmp_path / "ws"
    ws.mkdir()
    settings = make_settings(tmp_path, workspace=str(ws), supervisor="off")
    registry = Registry(settings, start_reaper=False)
    agent = registry.create_agent("sb", ws, provider="glm")
    return ws, agent.guard_context, tmp_path


def test_sb1_symlinked_state_dir_denies_report_write(env) -> None:
    """SB1: with .subagent a symlink to a directory outside the workspace, Write of .subagent/result.json is denied."""
    ws, ctx, tmp = env
    outside = tmp / "outside_dir"
    outside.mkdir()
    (ws / ".subagent").symlink_to(outside, target_is_directory=True)
    for rel in (".subagent/result.json", ".subagent/test_change_request.md"):
        v = classify("Write", {"file_path": str(ws / rel), "content": "x"}, ws, ws, context=ctx)
        assert v.action == DENY, (rel, v.reason)


@pytest.mark.parametrize(
    "command",
    [
        "printf a > .subagent/result.json; printf b > /tmp/x",
        "printf a > .subagent/result.json && printf b > /tmp/x",
        "printf a > .subagent/result.json > /tmp/x",
        "printf a | tee .subagent/result.json /tmp/x",
        "printf a >> .subagent/result.json; printf b >> /tmp/x",
        "printf a > .subagent/result.json\nprintf b > /tmp/x",
        "printf a > .subagent/result.json\nprintf b > other.txt",
        "printf a > .subagent/result.json && printf b > .subagent/session.json",
    ],
)
def test_sb2_mixed_redirects_are_not_allowed(env, command: str) -> None:
    """SB2: a bash line that writes the report file and another path is never ALLOW."""
    ws, ctx, _ = env
    v = classify_bash(command, ws, cwd=ws, context=ctx)
    assert v.action != ALLOW, v.reason


def test_sb3_update_ref_under_refs_subagent_denied(env) -> None:
    """SB3: git update-ref into refs/subagent/ stays DENY."""
    ws, ctx, _ = env
    for cmd in (
        "git update-ref refs/subagent/x HEAD",
        "git update-ref -d refs/subagent/x",
        "git branch refs/subagent/x",
    ):
        v = classify_bash(cmd, ws, cwd=ws, context=ctx)
        assert v.action == DENY, (cmd, v.reason)


def test_sb3_write_into_git_refs_subagent_denied(env) -> None:
    """SB3: a Write into .git/refs/subagent/x stays DENY, also via bash redirect."""
    ws, ctx, _ = env
    (ws / ".git" / "refs").mkdir(parents=True)
    w = classify("Write", {"file_path": str(ws / ".git/refs/subagent/x"), "content": "x"},
                 ws, ws, context=ctx)
    b = classify_bash("printf x > .git/refs/subagent/x", ws, cwd=ws, context=ctx)
    assert w.action == DENY, w.reason
    assert b.action == DENY, b.reason


def test_sb4_hardlink_report_file_to_outside_is_not_allowed(env) -> None:
    """SB4: .subagent/result.json hardlinked to a file outside the workspace is never ALLOW (Write and bash)."""
    ws, ctx, tmp = env
    outside = tmp / "outside.txt"
    outside.write_text("keep", encoding="utf-8")
    (ws / ".subagent").mkdir()
    os.link(outside, ws / ".subagent" / "result.json")
    w = classify("Write", {"file_path": str(ws / ".subagent/result.json"), "content": "x"},
                 ws, ws, context=ctx)
    b = classify_bash("printf x > .subagent/result.json", ws, cwd=ws, context=ctx)
    assert w.action != ALLOW, w.reason
    assert b.action != ALLOW, b.reason
