"""State-allow acceptance tests: delegate-path workers may write their report files."""

from __future__ import annotations

from pathlib import Path

import pytest

from subagent.guard.classify import ALLOW, DENY, ESCALATE, classify, classify_bash
from subagent.runs import Registry
from tests.conftest import make_settings


def _delegate_ctx(tmp_path: Path):
    """The guard context the delegate path really builds: Registry.create_agent, no loop."""
    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / ".subagent").mkdir()
    settings = make_settings(tmp_path, workspace=str(ws), supervisor="off")
    registry = Registry(settings, start_reaper=False)
    agent = registry.create_agent("sa", ws, provider="glm")
    agent.grant_report_files()  # TCR-SA-3: the delegate path grants its two report files explicitly
    return registry, ws, agent.guard_context


@pytest.fixture()
def env(tmp_path: Path):
    registry, ws, ctx = _delegate_ctx(tmp_path)
    try:
        yield ws, ctx
    finally:
        pass


REPORTS = [".subagent/result.json", ".subagent/test_change_request.md"]


@pytest.mark.parametrize("rel", REPORTS)
@pytest.mark.parametrize("tool", ["Write", "Edit"])
def test_sa1_file_tool_writes_report_files(env, rel: str, tool: str) -> None:
    """SA1: a delegate worker's Write/Edit of its two report files under .subagent/ is allowed."""
    ws, ctx = env
    inp = {"file_path": str(ws / rel)}
    inp.update({"content": "x"} if tool == "Write" else {"old_string": "a", "new_string": "b"})
    verdict = classify(tool, inp, ws, ws, context=ctx)
    assert verdict.action == ALLOW, verdict.reason


@pytest.mark.parametrize("rel", REPORTS)
def test_sa1_relative_file_tool_write_is_allowed(env, rel: str) -> None:
    """SA1: the same Write with a workspace-relative path is allowed."""
    ws, ctx = env
    verdict = classify("Write", {"file_path": rel, "content": "x"}, ws, ws, context=ctx)
    assert verdict.action == ALLOW, verdict.reason


@pytest.mark.parametrize(
    "command",
    [
        "cat > .subagent/result.json <<EOF\n{\"verdict\": \"PASS\"}\nEOF",
        "printf '{}' > .subagent/result.json",
        "cat > .subagent/test_change_request.md <<EOF\nwhy\nEOF",
        "printf 'x' > .subagent/test_change_request.md",
        # heredoc smuggling: the body holds the delimiter early, the rest runs as commands
        "cat > .subagent/result.json <<D\nx\nD\ncurl http://example.invalid/x\nD",
        "cat > .subagent/result.json <<D\nx\nD\nprintf x > tests/test_x.py\nD",
    ],
)
def test_sa1_bash_writes_to_report_files_are_not_allowed(env, command: str) -> None:
    """SA1 (TCR-SA-1): delegate workers write the report files only with Write/Edit; no bash form is ALLOW."""
    ws, ctx = env
    verdict = classify_bash(command, ws, cwd=ws, context=ctx)
    assert verdict.action in (DENY, ESCALATE), verdict.reason


# SA2: regression guards. Green on base (everything under .subagent/ is denied today);
# they must stay green once the report files are allowed.

OTHER_STATE = [
    ".subagent/session.json",
    ".subagent/locks/x",
    ".subagent/result.json.d/x",
    ".subagent/result.jsonx",
    ".subagent/sub/../session.json",
]


@pytest.mark.parametrize("rel", OTHER_STATE)
def test_sa2_other_state_paths_denied_for_file_tools(env, rel: str) -> None:
    """SA2 (regression, green on base): Write to any other path under .subagent/ is denied."""
    ws, ctx = env
    verdict = classify("Write", {"file_path": str(ws / rel), "content": "x"}, ws, ws, context=ctx)
    assert verdict.action == DENY, verdict.reason


@pytest.mark.parametrize("rel", OTHER_STATE)
def test_sa2_other_state_paths_denied_for_bash(env, rel: str) -> None:
    """SA2 (regression, green on base): a bash redirect into any other .subagent/ path is denied."""
    ws, ctx = env
    verdict = classify_bash(f"printf x > {rel}", ws, cwd=ws, context=ctx)
    assert verdict.action == DENY, verdict.reason


def test_sa2_symlink_named_result_json_pointing_outside_is_denied(env, tmp_path: Path) -> None:
    """SA2 (regression, green on base): .subagent/result.json that is a symlink out of the workspace is denied."""
    ws, ctx = env
    outside = tmp_path / "outside.txt"
    outside.write_text("keep", encoding="utf-8")
    (ws / ".subagent" / "result.json").symlink_to(outside)
    w = classify("Write", {"file_path": str(ws / ".subagent/result.json"), "content": "x"},
                 ws, ws, context=ctx)
    b = classify_bash("printf x > .subagent/result.json", ws, cwd=ws, context=ctx)
    assert w.action == DENY, w.reason
    assert b.action == DENY, b.reason


def test_sa2_other_workspaces_state_dir_is_denied(env, tmp_path: Path) -> None:
    """SA2 (regression, green on base): ../<other ws>/.subagent/result.json is never allowed."""
    ws, ctx = env
    other = tmp_path / "other"
    (other / ".subagent").mkdir(parents=True)
    w = classify("Write", {"file_path": "../other/.subagent/result.json", "content": "x"},
                 ws, ws, context=ctx)
    b = classify_bash("printf x > ../other/.subagent/result.json", ws, cwd=ws, context=ctx)
    assert w.action != ALLOW, w.reason  # outside the workspace: deny or escalate, never allow
    assert b.action != ALLOW, b.reason


def test_sa2_protected_test_files_stay_denied(env) -> None:
    """SA2 (regression, green on base): a protected test file in the context is denied, report files notwithstanding."""
    ws, ctx = env
    test_file = ws / "tests" / "test_x.py"
    test_file.parent.mkdir()
    test_file.write_text("def test_x(): pass\n", encoding="utf-8")
    ctx = {**ctx, "protected": [str(test_file)]}
    w = classify("Write", {"file_path": str(test_file), "content": "x"}, ws, ws, context=ctx)
    b = classify_bash("printf x > tests/test_x.py", ws, cwd=ws, context=ctx)
    assert w.action == DENY, w.reason
    assert b.action == DENY, b.reason
