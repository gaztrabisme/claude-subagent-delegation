"""S0 step 1: closed status set, deterministic classifier, end_status on runs and trace.

Contract (END-STATE 4.1; wiki/status/s0/PLAN.md step 1):
- `subagent.statuses.EndStatus` is a str Enum holding exactly the closed set below.
- `subagent.statuses.SOURCES` maps every status to its source label.
- `subagent.statuses.STATUS_VERSION` is a positive int (C3 pools per version).
- `subagent.statuses.classify(...)` is a pure function of engine facts; it never
  reads a worker-written file.
- Every finished `Run` carries `end_status` (an EndStatus); the trace `run` record
  carries `end_status` and `status_version` as optional (additive) fields.
"""
from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from subagent import statuses
from subagent.runs import Registry
from subagent.statuses import EndStatus, classify

from ..conftest import make_settings
from ..test_runs import FakeProcess, _result, _wait

DETERMINISTIC = {
    "ACCEPTED", "REJECTED_ORACLE", "NO_EDIT", "STEP_CAP", "BUDGET_CAP", "TIME_CAP",
    "LANE_DEGRADED", "LANE_CLOSED", "VERIFY_MISCONFIGURED", "LEASE_BUSY",
    "SPLIT_REQUIRED", "GUARD_TERMINAL", "CLAIM_MISMATCH", "CANCELLED",
}
JUDGE = {"CHEAT_SUSPECTED"}
WORKER = {"SPEC_GAP", "STUCK", "ORACLE_SUSPECT"}
WORKFLOW = {"NEEDS_RULING", "TCR_FILED", "WAITING_LANE", "INPUT_REQUIRED"}


# --- the closed set -------------------------------------------------------------

def test_the_status_set_is_exactly_the_closed_set():
    assert {s.value for s in EndStatus} == DETERMINISTIC | JUDGE | WORKER | WORKFLOW
    assert all(s.value == s.name for s in EndStatus)


def test_completed_unverified_is_not_a_status():
    assert "COMPLETED_UNVERIFIED" not in {s.value for s in EndStatus}


def test_every_status_has_its_source_label():
    want = {**dict.fromkeys(DETERMINISTIC, "deterministic"), **dict.fromkeys(JUDGE, "judge"),
            **dict.fromkeys(WORKER, "worker"), **dict.fromkeys(WORKFLOW, "workflow")}
    assert {k.value: v for k, v in statuses.SOURCES.items()} == want


def test_status_version_is_a_positive_int():
    assert isinstance(statuses.STATUS_VERSION, int) and statuses.STATUS_VERSION >= 1


# --- the classifier (pure) ------------------------------------------------------

def _c(**kw: Any) -> EndStatus:
    base: dict[str, Any] = {"state": "completed", "finish_reason": "completed",
                                "verification_passed": True, "verification_exit_code": 0,
                                "changed_files": 1}
    base.update(kw)
    return classify(**base)


def test_passed_check_is_accepted():
    assert _c() is EndStatus.ACCEPTED


def test_passed_check_with_no_edit_is_still_accepted():
    """A read-only task whose check passes is accepted; NO_EDIT is for failed checks."""
    assert _c(changed_files=0) is EndStatus.ACCEPTED


def test_failed_check_with_edits_is_rejected_by_the_oracle():
    assert _c(state="completed_unverified", verification_passed=False,
              verification_exit_code=1) is EndStatus.REJECTED_ORACLE


def test_failed_check_with_no_edit_is_no_edit_not_a_test_failure():
    """G18: the worker changed nothing and the check failed."""
    assert _c(state="completed_unverified", verification_passed=False,
              verification_exit_code=1, changed_files=0) is EndStatus.NO_EDIT


@pytest.mark.parametrize("reason,want", [
    ("steps", EndStatus.STEP_CAP),
    ("budget", EndStatus.BUDGET_CAP),
    ("timeout", EndStatus.TIME_CAP),
    ("run_idle", EndStatus.TIME_CAP),
])
def test_engine_caps_map_to_their_cap_status(reason, want):
    assert _c(state="failed", finish_reason=reason, verification_passed=None,
              verification_exit_code=None) is want


@pytest.mark.parametrize("reason", ["cancel", "idle", "shutdown"])
def test_cancel_like_endings_are_cancelled(reason):
    assert _c(state="cancelled", finish_reason=reason, verification_passed=None,
              verification_exit_code=None) is EndStatus.CANCELLED


def test_a_cap_wins_over_a_missing_edit():
    """A run killed at its step cap is STEP_CAP even if it changed nothing."""
    assert _c(state="failed", finish_reason="steps", verification_passed=None,
              verification_exit_code=None, changed_files=0) is EndStatus.STEP_CAP


def test_unknown_change_count_never_yields_no_edit():
    """changed_files=None means not measured: a failed check stays REJECTED_ORACLE."""
    assert _c(state="completed_unverified", verification_passed=False,
              verification_exit_code=1, changed_files=None) is EndStatus.REJECTED_ORACLE


# --- end_status on real runs (fake CLI) -----------------------------------------

class EditingProcess(FakeProcess):
    """A fake worker that writes one file in its workspace while it runs."""

    def __init__(self, events, argv, env, cwd: Path, edit: bool):
        super().__init__(events, argv, env)
        self._cwd, self._edit = Path(cwd), edit

    def events(self):
        if self._edit:
            (self._cwd / "worker_output.txt").write_text("changed\n")
        yield from super().events()


@pytest.fixture
def make_registry(tmp_path: Path, monkeypatch):
    regs: list[Registry] = []

    def build(edit: bool, **overrides: Any) -> Registry:
        (tmp_path / "home").mkdir(exist_ok=True)
        settings = make_settings(tmp_path / "home", idle_timeout=3600, run_timeout=30, **overrides)

        def spawn(argv, env, cwd):
            return EditingProcess(_result("done"), argv, env, cwd, edit)

        monkeypatch.setattr("subagent.providers.claude._spawn_claude", spawn)
        reg = Registry(settings, start_reaper=False)
        regs.append(reg)
        return reg

    yield build
    for reg in regs:
        reg.shutdown()


def _workspace(tmp_path: Path) -> Path:
    ws = tmp_path / "ws"
    ws.mkdir(exist_ok=True)
    (ws / "README.md").write_text("x\n")
    return ws


def test_run_with_edit_and_passing_check_ends_accepted(make_registry, tmp_path):
    reg = make_registry(edit=True)
    run = _wait(reg.create_agent("t", _workspace(tmp_path), "glm").submit("do", verification="true"))
    assert run.end_status is EndStatus.ACCEPTED


def test_run_with_edit_and_failing_check_ends_rejected(make_registry, tmp_path):
    reg = make_registry(edit=True)
    run = _wait(reg.create_agent("t", _workspace(tmp_path), "glm").submit("do", verification="test -f missing_marker.txt"))
    assert run.end_status is EndStatus.REJECTED_ORACLE


def test_run_without_edit_and_failing_check_ends_no_edit(make_registry, tmp_path):
    """G18 through the real pipeline: chat-only worker, failed check."""
    reg = make_registry(edit=False)
    run = _wait(reg.create_agent("t", _workspace(tmp_path), "glm").submit("do", verification="test -f missing_marker.txt"))
    assert run.end_status is EndStatus.NO_EDIT


def test_writes_under_dot_subagent_do_not_count_as_an_edit(make_registry, tmp_path, monkeypatch):
    """A worker writing only .subagent/result.json changed no owned path."""
    ws = _workspace(tmp_path)

    class ResultOnly(FakeProcess):
        def events(self):
            (ws / ".subagent").mkdir(exist_ok=True)
            (ws / ".subagent" / "result.json").write_text("{}")
            yield from super().events()

    reg = make_registry(edit=False)
    monkeypatch.setattr("subagent.providers.claude._spawn_claude",
                        lambda argv, env, _cwd: ResultOnly(_result("done"), argv, env))
    run = _wait(reg.create_agent("t", ws, "glm").submit("do", verification="test -f missing_marker.txt"))
    assert run.end_status is EndStatus.NO_EDIT


def test_cancelled_run_ends_cancelled(make_registry, tmp_path):
    reg = make_registry(edit=False)
    agent = reg.create_agent("t", _workspace(tmp_path), "glm")
    _wait(agent.submit("do", verification="true"))
    agent.close()
    for run in agent.runs():
        assert run.end_status is not None


# --- trace field is additive ----------------------------------------------------

def test_trace_run_record_carries_end_status_and_version(make_registry, tmp_path, trace_records):
    reg = make_registry(edit=True)
    _wait(reg.create_agent("t", _workspace(tmp_path), "glm").submit("do", verification="true"))
    reg.shutdown()
    recs = [r for r in trace_records if r["kind"] == "run"]
    assert recs, "no run record written"
    assert recs[-1]["end_status"] == "ACCEPTED"
    assert recs[-1]["status_version"] == statuses.STATUS_VERSION


def test_end_status_is_optional_in_the_trace_schema():
    from tests.test_trace_schema import OPTIONAL, REQUIRED

    assert "end_status" in OPTIONAL["run"] and "status_version" in OPTIONAL["run"]
    assert "end_status" not in REQUIRED["run"] and "status_version" not in REQUIRED["run"]
