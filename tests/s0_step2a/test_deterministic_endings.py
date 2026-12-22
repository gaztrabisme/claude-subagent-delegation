"""S0 step 2a: the remaining deterministic endings (wiki/status/s0/PLAN.md).

Contract added to `subagent.statuses.classify` (all keyword-only, all optional so
step-1 callers keep working):

- `steps_used: int | None`, `step_limit: int | None`: the engine's own step count.
  A run that used more steps than its limit is STEP_CAP whatever the driver said
  (DeepSeek dsh overran 75/60 and 95/90; a claude-driver review overran 48/30).
- `verification_command: str | None`, `verification_output: str | None`: a check that
  failed because its tooling never ran a test is VERIFY_MISCONFIGURED, not
  REJECTED_ORACLE and not NO_EDIT (replay G13). Signals: exit 126 or 127; pytest
  exit 4 (usage error) or 5 (no tests collected) when the command runs pytest; or
  output containing one of `statuses.TOOLING_MARKERS`.
- finish_reason "lease_busy" -> LEASE_BUSY; "no_lane" -> LANE_CLOSED;
  "error" / "auth" / "refused" on a failed run -> LANE_DEGRADED.

`runs._classify_run(run)` passes `run.usage.steps`, `run.step_limit`,
`run.verification` and the verification output to `classify`.
"""
from __future__ import annotations

import pytest

from subagent import runs, statuses
from subagent.statuses import EndStatus, classify
from subagent.verify import VerificationResult


def _c(**kw):
    base = {"state": "completed_unverified", "finish_reason": "completed",
            "verification_passed": False, "verification_exit_code": 1, "changed_files": 1}
    base.update(kw)
    return classify(**base)


# --- STEP_CAP from the engine's own count -------------------------------------

def test_overrun_with_completed_reason_is_step_cap():
    assert _c(state="completed", verification_passed=True, verification_exit_code=0,
              steps_used=95, step_limit=90) is EndStatus.STEP_CAP


def test_overrun_beats_a_failed_check():
    assert _c(steps_used=75, step_limit=60) is EndStatus.STEP_CAP


def test_exactly_at_the_limit_is_not_a_cap():
    assert _c(state="completed", verification_passed=True, verification_exit_code=0,
              steps_used=60, step_limit=60) is EndStatus.ACCEPTED


@pytest.mark.parametrize("used,limit", [(None, 60), (95, None), (None, None)])
def test_unknown_count_or_limit_is_not_a_cap(used, limit):
    assert _c(state="completed", verification_passed=True, verification_exit_code=0,
              steps_used=used, step_limit=limit) is EndStatus.ACCEPTED


@pytest.mark.parametrize("used", [True, "95", 95.5, -1])
def test_non_int_step_count_is_ignored(used):
    assert _c(state="completed", verification_passed=True, verification_exit_code=0,
              steps_used=used, step_limit=60) is EndStatus.ACCEPTED


def test_cancel_still_wins_over_an_overrun():
    assert _c(state="cancelled", finish_reason="cancel",
              steps_used=95, step_limit=90) is EndStatus.CANCELLED


# --- VERIFY_MISCONFIGURED: tooling failed before any test ran (G13) ----------------

@pytest.mark.parametrize("code", [126, 127])
def test_exec_failure_codes_are_misconfigured(code):
    assert _c(verification_exit_code=code, verification_command="./check.sh") \
        is EndStatus.VERIFY_MISCONFIGURED


@pytest.mark.parametrize("code", [126, 127])
def test_exec_failure_with_no_edit_is_still_misconfigured(code):
    assert _c(verification_exit_code=code, changed_files=0) is EndStatus.VERIFY_MISCONFIGURED


@pytest.mark.parametrize("cmd", ["pytest -q tests/x.py", "uv run pytest tests",
                                 "python -m pytest -q", "PYTHONPATH=src pytest tests"])
@pytest.mark.parametrize("code", [4, 5])
def test_pytest_usage_and_no_tests_are_misconfigured(cmd, code):
    assert _c(verification_exit_code=code, verification_command=cmd) \
        is EndStatus.VERIFY_MISCONFIGURED


@pytest.mark.parametrize("code", [4, 5])
def test_codes_4_and_5_from_other_tools_are_oracle_rejections(code):
    assert _c(verification_exit_code=code, verification_command="./check.sh") \
        is EndStatus.REJECTED_ORACLE


def test_tooling_markers_are_a_nonempty_tuple_of_strings():
    assert isinstance(statuses.TOOLING_MARKERS, tuple) and statuses.TOOLING_MARKERS
    assert all(isinstance(m, str) and m for m in statuses.TOOLING_MARKERS)


@pytest.mark.parametrize("out", ["sh: pytest: command not found",
                                 "/usr/bin/python3: No module named pytest"])
def test_tooling_marker_in_output_is_misconfigured(out):
    assert any(m in out for m in statuses.TOOLING_MARKERS)
    assert _c(verification_exit_code=1, verification_output=out) \
        is EndStatus.VERIFY_MISCONFIGURED


def test_marker_on_a_passing_check_does_not_change_accepted():
    assert _c(state="completed", verification_passed=True, verification_exit_code=0,
              verification_output="command not found") is EndStatus.ACCEPTED


def test_plain_assertion_failure_is_still_an_oracle_rejection():
    assert _c(verification_exit_code=1, verification_command="pytest -q",
              verification_output="FAILED tests/test_x.py::test_a - assert 1 == 2") \
        is EndStatus.REJECTED_ORACLE


# --- lane and lease endings ----------------------------------------------------------

def test_lease_busy_reason():
    assert _c(state="failed", finish_reason="lease_busy", verification_passed=None,
              verification_exit_code=None, changed_files=None) is EndStatus.LEASE_BUSY


def test_no_lane_is_lane_closed():
    assert _c(state="failed", finish_reason="no_lane", verification_passed=None,
              verification_exit_code=None, changed_files=None) is EndStatus.LANE_CLOSED


@pytest.mark.parametrize("reason", ["error", "auth", "refused"])
def test_failed_lane_reasons_are_lane_degraded(reason):
    assert _c(state="failed", finish_reason=reason, verification_passed=None,
              verification_exit_code=None, changed_files=None) is EndStatus.LANE_DEGRADED


# --- the run-level wiring --------------------------------------------------------------

def _run(**kw) -> runs.Run:
    run = runs.Run(run_id="run-x", agent_id="a-x", prompt="p")
    for k, v in kw.items():
        setattr(run, k, v)
    return run


def test_classify_run_uses_the_engine_step_count():
    run = _run(state="completed", finish_reason="completed", step_limit=30, changed_files=1,
               verification_result=VerificationResult("pytest -q", True, "ok", exit_code=0))
    run.usage.steps = 48
    assert runs._classify_run(run) is EndStatus.STEP_CAP


def test_classify_run_passes_command_and_output():
    run = _run(state="completed_unverified", finish_reason="completed", changed_files=1,
               verification="uv run pytest -q",
               verification_result=VerificationResult(
                   "uv run pytest -q", False, "exited 5", exit_code=5, output="no tests ran"))
    assert runs._classify_run(run) is EndStatus.VERIFY_MISCONFIGURED
