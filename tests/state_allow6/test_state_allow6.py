"""state_allow6 acceptance tests: exact-case allowlist, leading // paths."""

from __future__ import annotations

from pathlib import Path

import pytest

from subagent.guard.classify import ALLOW, DENY, classify
from subagent.runs import Registry
from tests.conftest import make_settings

REVIEW_ALLOW = [
    ".subagent/review/result.json",
    ".subagent/review/tests_result.json",
    ".subagent/review/goal_result.json",
]


def _build(tmp_path: Path, role: str = "delegate"):
    ws = tmp_path / "ws"
    (ws / ".subagent" / "review").mkdir(parents=True)
    (ws / "tests").mkdir()
    test_file = ws / "tests" / "test_x.py"
    test_file.write_text("def test_x(): pass\n", encoding="utf-8")
    settings = make_settings(tmp_path, workspace=str(ws), supervisor="off")
    agent = Registry(settings, start_reaper=False).create_agent("sf", ws, provider="glm")
    agent.grant_report_files()  # TCR-SA-3: the delegate path grants its two report files explicitly
    if role == "reviewer":
        agent.guard_context.update({"state_allow": list(REVIEW_ALLOW)})
    agent.guard_context["protected"] = [str(test_file)]
    return ws, agent.guard_context, test_file


def _write(ws: Path, ctx: dict, path: str):
    return classify("Write", {"file_path": path, "content": "x"}, ws, ws, context=ctx)


@pytest.mark.parametrize(
    "role,rel",
    [
        ("delegate", ".subagent/RESULT.json"),
        ("delegate", ".subagent/Result.json"),
        ("delegate", ".subagent/TEST_CHANGE_REQUEST.md"),
        ("delegate", ".subagent/test_change_request.MD"),
        ("delegate", ".subagent/teﬆ_change_request.md"),
        ("reviewer", ".subagent/REVIEW/result.json"),
        ("reviewer", ".subagent/review/RESULT.json"),
        ("reviewer", ".subagent/review/teﬆs_result.json"),
    ],
)
def test_sf1_case_variants_and_lookalikes_are_denied(tmp_path, role: str, rel: str) -> None:
    """SF1: a case variant or look-alike of an allowlisted name is DENY (exact-case match), absolute and relative."""
    ws, ctx, _ = _build(tmp_path, role)
    for path in (str(ws / rel), rel):
        v = _write(ws, ctx, path)
        assert v.action == DENY, (path, v.reason)


def test_sf1_exact_names_still_allowed(tmp_path) -> None:
    """SF1 (regression, green expected): the exact-case names stay ALLOW."""
    ws, ctx, _ = _build(tmp_path)
    for rel in (".subagent/result.json", ".subagent/test_change_request.md"):
        assert _write(ws, ctx, str(ws / rel)).action == ALLOW, rel


def _slash(ws: Path, rel: str) -> str:
    return "/" + str(ws / rel)  # exactly two leading slashes


@pytest.mark.parametrize(
    "rel", [".subagent/session.json", ".subagent/handoff.json", ".subagent/result.json/x",
            ".subagent/locks/x"],
)
def test_sf2_double_slash_state_paths_are_denied(tmp_path, rel: str) -> None:
    """SF2: a Write to //<ws>/.subagent/<non-report path> is DENY."""
    ws, ctx, _ = _build(tmp_path)
    path = _slash(ws, rel)
    assert path.startswith("//") and not path.startswith("///")
    v = _write(ws, ctx, path)
    assert v.action == DENY, (path, v.reason)


def test_sf2_double_slash_protected_test_file_is_denied(tmp_path) -> None:
    """SF2: a Write to a //-prefixed protected test file is DENY."""
    ws, ctx, test_file = _build(tmp_path)
    path = "/" + str(test_file)
    v = _write(ws, ctx, path)
    assert v.action == DENY, (path, v.reason)


@pytest.mark.parametrize("rel", [".subagent/result.json", ".subagent/test_change_request.md"])
def test_sf2_double_slash_report_file_matches_plain_form(tmp_path, rel: str) -> None:
    """SF2: a //-prefixed report file is DENY (fail closed) or the same verdict as its plain form; never looser."""
    ws, ctx, _ = _build(tmp_path)
    plain = _write(ws, ctx, str(ws / rel)).action
    slashed = _write(ws, ctx, _slash(ws, rel)).action
    assert slashed in (DENY, plain), (rel, plain, slashed)
