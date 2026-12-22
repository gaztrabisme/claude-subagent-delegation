"""Closed set of run endings and the deterministic classifier (S0 step 1).

`EndStatus` is the single vocabulary for how a delegated run ended. `SOURCES`
names who may assign each status. `classify` is a pure function of engine
facts (state, finish_reason, verification result and changed-file count); it
never reads a worker-written file.
"""

from __future__ import annotations

import os
import re
from enum import StrEnum
from typing import Any


class EndStatus(StrEnum):
    ACCEPTED = "ACCEPTED"
    REJECTED_ORACLE = "REJECTED_ORACLE"
    NO_EDIT = "NO_EDIT"
    STEP_CAP = "STEP_CAP"
    BUDGET_CAP = "BUDGET_CAP"
    TIME_CAP = "TIME_CAP"
    LANE_DEGRADED = "LANE_DEGRADED"
    LANE_CLOSED = "LANE_CLOSED"
    VERIFY_MISCONFIGURED = "VERIFY_MISCONFIGURED"
    LEASE_BUSY = "LEASE_BUSY"
    SPLIT_REQUIRED = "SPLIT_REQUIRED"
    GUARD_TERMINAL = "GUARD_TERMINAL"
    CLAIM_MISMATCH = "CLAIM_MISMATCH"
    CANCELLED = "CANCELLED"
    CHEAT_SUSPECTED = "CHEAT_SUSPECTED"
    SPEC_GAP = "SPEC_GAP"
    STUCK = "STUCK"
    ORACLE_SUSPECT = "ORACLE_SUSPECT"
    NEEDS_RULING = "NEEDS_RULING"
    TCR_FILED = "TCR_FILED"
    WAITING_LANE = "WAITING_LANE"
    INPUT_REQUIRED = "INPUT_REQUIRED"


SOURCES: dict[EndStatus, str] = {
    EndStatus.ACCEPTED: "deterministic",
    EndStatus.REJECTED_ORACLE: "deterministic",
    EndStatus.NO_EDIT: "deterministic",
    EndStatus.STEP_CAP: "deterministic",
    EndStatus.BUDGET_CAP: "deterministic",
    EndStatus.TIME_CAP: "deterministic",
    EndStatus.LANE_DEGRADED: "deterministic",
    EndStatus.LANE_CLOSED: "deterministic",
    EndStatus.VERIFY_MISCONFIGURED: "deterministic",
    EndStatus.LEASE_BUSY: "deterministic",
    EndStatus.SPLIT_REQUIRED: "deterministic",
    EndStatus.GUARD_TERMINAL: "deterministic",
    EndStatus.CLAIM_MISMATCH: "deterministic",
    EndStatus.CANCELLED: "deterministic",
    EndStatus.CHEAT_SUSPECTED: "judge",
    EndStatus.SPEC_GAP: "worker",
    EndStatus.STUCK: "worker",
    EndStatus.ORACLE_SUSPECT: "worker",
    EndStatus.NEEDS_RULING: "workflow",
    EndStatus.TCR_FILED: "workflow",
    EndStatus.WAITING_LANE: "workflow",
    EndStatus.INPUT_REQUIRED: "workflow",
}

# Bumped when the status vocabulary or classifier rules change (C3 pools per version).
STATUS_VERSION = 1

# Step 2b: statuses a worker may raise in its result file, with capped evidence.
WORKER_RAISABLE: frozenset[EndStatus] = frozenset({
    EndStatus.SPEC_GAP,
    EndStatus.STUCK,
    EndStatus.ORACLE_SUSPECT,
})
EVIDENCE_MAX_CHARS = 2000

# Step 2a rules: engine step overrun, lease_busy, and tooling-failure detection.
_CAPS = {
    "steps": EndStatus.STEP_CAP,
    "budget": EndStatus.BUDGET_CAP,
    "timeout": EndStatus.TIME_CAP,
    "run_idle": EndStatus.TIME_CAP,
}
_CANCELLED_REASONS = frozenset({"cancel", "idle", "shutdown"})
_STUCK_REASONS = frozenset({"loop", "no_progress"})
TOOLING_MARKERS: tuple[str, ...] = (
    "command not found",
    "No module named pytest",
)
# Output that shows a test ran is a test result, whatever text it quotes (2a review r1).
_TEST_RESULTS = re.compile(
    r"\b\d+ (?:passed|failed|errors?)\b|^(?:FAILED|ERROR) ", re.MULTILINE
)
_PYTHON = re.compile(r"python(?:\d+(?:\.\d+)*)?")


def _is_real_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _runs_pytest(command: Any) -> bool:
    if not isinstance(command, str):
        return False
    tokens = command.split()
    while tokens and "=" in tokens[0] and tokens[0].split("=", 1)[0].replace("_", "").isalnum():
        tokens.pop(0)
    while tokens:
        if tokens[:2] == ["uv", "run"]:
            tokens = tokens[2:]
        else:
            break
    if not tokens:
        return False
    program = os.path.basename(tokens[0])
    if program == "pytest":
        return True
    return bool(_PYTHON.fullmatch(program)) and tokens[1:3] == ["-m", "pytest"]


def _tooling_failure(
    verification_exit_code: Any,
    verification_command: Any,
    verification_output: Any,
) -> bool:
    if verification_exit_code in (126, 127):
        return True
    if verification_exit_code in (4, 5) and _runs_pytest(verification_command):
        return True
    if not isinstance(verification_output, str) or _TEST_RESULTS.search(verification_output):
        return False
    return any(marker in verification_output for marker in TOOLING_MARKERS)


def classify(
    *,
    state: Any,
    finish_reason: Any,
    verification_passed: Any,
    verification_exit_code: Any,
    changed_files: Any,
    verification_blocked: bool = False,
    steps_used: int | None = None,
    step_limit: int | None = None,
    verification_command: str | None = None,
    verification_output: str | None = None,
) -> EndStatus:
    """Map engine facts to one closed status. Caps win over every other fact."""
    cap = _CAPS.get(finish_reason)
    if cap is not None:
        return cap
    if state == "cancelled" or finish_reason in _CANCELLED_REASONS:
        return EndStatus.CANCELLED
    if (
        _is_real_int(steps_used)
        and _is_real_int(step_limit)
        and step_limit > 0
        and steps_used >= 0
        and steps_used > step_limit
    ):
        return EndStatus.STEP_CAP
    if finish_reason in _STUCK_REASONS:
        return EndStatus.STUCK
    if finish_reason == "no_lane":
        return EndStatus.LANE_CLOSED
    if finish_reason == "lease_busy":
        return EndStatus.LEASE_BUSY
    if verification_blocked:
        return EndStatus.VERIFY_MISCONFIGURED
    if state == "failed":
        return EndStatus.LANE_DEGRADED
    if verification_passed is True:
        return EndStatus.ACCEPTED
    if verification_passed is False:
        if _tooling_failure(
            verification_exit_code, verification_command, verification_output
        ):
            return EndStatus.VERIFY_MISCONFIGURED
        if changed_files == 0:
            return EndStatus.NO_EDIT
        return EndStatus.REJECTED_ORACLE
    # Any other ending (error, auth, refused, unknown) -> LANE_DEGRADED for now
    # refined in step 2
    return EndStatus.LANE_DEGRADED


def parse_worker_raise(obj: Any) -> dict[str, Any] | None:
    """Parse an untrusted worker result's `raise` field; None when invalid."""
    try:
        if not isinstance(obj, dict):
            return None
        raised = obj.get("raise")
        if not isinstance(raised, dict):
            return None
        status = raised.get("status")
        evidence = raised.get("evidence")
        if not isinstance(status, str) or not isinstance(evidence, str):
            return None
        try:
            parsed = EndStatus(status)
        except ValueError:
            return None
        if parsed not in WORKER_RAISABLE or not evidence.strip():
            return None
        return {"status": parsed, "evidence": evidence[:EVIDENCE_MAX_CHARS]}
    except Exception:  # noqa: BLE001 - untrusted input must never raise
        return None


def apply_worker_raise(engine: EndStatus, raised: dict[str, Any] | None) -> EndStatus:
    """Let a worker raise replace only REJECTED_ORACLE or NO_EDIT; else engine wins."""
    if engine not in (EndStatus.REJECTED_ORACLE, EndStatus.NO_EDIT):
        return engine
    if not isinstance(raised, dict):
        return engine
    status = raised.get("status")
    if isinstance(status, str):
        try:
            status = EndStatus(status)
        except ValueError:
            return engine
    if isinstance(status, EndStatus) and status in WORKER_RAISABLE:
        return status
    return engine
