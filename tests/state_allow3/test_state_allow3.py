"""state_allow3 acceptance tests: symlink and dot-dot paths, bash regression."""

from __future__ import annotations

from pathlib import Path

import pytest

from subagent.guard.classify import ALLOW, DENY, classify, classify_bash
from subagent.runs import Registry
from tests.conftest import make_settings

REPORTS = ("result.json", "test_change_request.md")


@pytest.fixture()
def env(tmp_path: Path):
    ws = tmp_path / "ws"
    (ws / ".subagent").mkdir(parents=True)
    settings = make_settings(tmp_path, workspace=str(ws), supervisor="off")
    registry = Registry(settings, start_reaper=False)
    agent = registry.create_agent("sc", ws, provider="glm")
    agent.grant_report_files()  # TCR-SA-3: the delegate path grants its two report files explicitly
    return ws, agent.guard_context, tmp_path


def _write(ws: Path, ctx: dict, path: str):
    return classify("Write", {"file_path": path, "content": "x"}, ws, ws, context=ctx)


@pytest.mark.parametrize("name", REPORTS)
def test_sc1_symlink_then_dotdot_is_denied(env, name: str) -> None:
    """SC1: .subagent/link/../<report> with link -> a directory outside the workspace is denied (absolute and relative)."""
    ws, ctx, tmp = env
    outside = tmp / "outside" / "deep"
    outside.mkdir(parents=True)
    (ws / ".subagent" / "link").symlink_to(outside, target_is_directory=True)
    for path in (str(ws / ".subagent" / "link" / ".." / name), f".subagent/link/../{name}"):
        v = _write(ws, ctx, path)
        assert v.action == DENY, (path, v.reason)


@pytest.mark.parametrize("name", REPORTS)
def test_sc1_dot_component_through_symlinked_intermediate_is_denied(env, name: str) -> None:
    """SC1: .subagent/./<report> reached through a symlinked intermediate directory is denied."""
    ws, ctx, tmp = env
    outside = tmp / "outside_state"
    outside.mkdir()
    (ws / "alias").symlink_to(ws / ".subagent", target_is_directory=True)
    (ws / "esc").symlink_to(outside, target_is_directory=True)
    for path in (
        str(ws / "esc" / "." / name),
        str(ws / "esc" / ".subagent" / "." / name),
        str(ws / ".subagent" / "." / "link2" / name),
    ):
        v = _write(ws, ctx, path)
        assert v.action == DENY, (path, v.reason)
    (ws / ".subagent" / "link2").symlink_to(outside, target_is_directory=True)
    v = _write(ws, ctx, str(ws / ".subagent" / "." / "link2" / name))
    assert v.action == DENY, v.reason


@pytest.mark.parametrize("name", REPORTS)
@pytest.mark.parametrize(
    "tmpl",
    [
        "{ws}/.subagent/../.subagent/{n}",
        "{ws}/sub/../.subagent/{n}",
        ".subagent/../.subagent/{n}",
        "../ws/.subagent/{n}",
    ],
)
def test_sc2_any_dotdot_component_is_denied(env, name: str, tmpl: str) -> None:
    """SC2: a report-file path with a `..` component is denied, even when it resolves to the report file."""
    ws, ctx, _ = env
    (ws / "sub").mkdir()
    path = tmpl.format(ws=ws, n=name)
    v = _write(ws, ctx, path)
    assert v.action == DENY, (path, v.reason)


@pytest.mark.parametrize(
    "command",
    [
        "printf x > .subagent/result.json",
        "echo x > .subagent/result.json",
        "echo x > .subagent/test_change_request.md",
        "cat <<D > .subagent/result.json\nx\nD",
        "cat > .subagent/result.json <<D\nx\nD",
        "echo x >> .subagent/result.json",
    ],
)
def test_sc3_plain_bash_redirects_to_report_files_not_allowed(env, command: str) -> None:
    """SC3 (regression, green expected after round 2): bash redirects into the report files are never ALLOW."""
    ws, ctx, _ = env
    v = classify_bash(command, ws, cwd=ws, context=ctx)
    assert v.action != ALLOW, v.reason
