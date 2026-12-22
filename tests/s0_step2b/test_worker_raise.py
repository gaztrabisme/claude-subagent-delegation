"""S0 step 2b: worker-raised statuses (wiki/status/s0/PLAN.md, END-STATE 4.1).

Contract (all in `subagent.statuses` unless named):

- `WORKER_RAISABLE = frozenset({SPEC_GAP, STUCK, ORACLE_SUSPECT})`.
- `parse_worker_raise(obj) -> dict | None`: from the worker's result object (untrusted),
  read `obj["raise"] = {"status": str, "evidence": str}`. Valid only when status is in
  WORKER_RAISABLE and evidence is a non-empty str after strip. Returns
  {"status": EndStatus, "evidence": str} with evidence cut to EVIDENCE_MAX_CHARS (2000);
  anything else (missing, wrong types, other statuses, ACCEPTED) -> None. Never raises.
- `apply_worker_raise(engine, raised) -> EndStatus`: the raise replaces the engine
  status ONLY when the engine status is REJECTED_ORACLE or NO_EDIT. Caps, cancel,
  lane, verify, lease and ACCEPTED always win: a worker can neither hide a pass nor
  turn a cap or a lane failure into its own story.
- `runs.read_worker_raise(root: Path) -> dict | None`: reads `<root>/.subagent/result.json`
  without following a symlink (the file or `.subagent`), at most 64 KiB, JSON object only;
  any problem -> None. Then `parse_worker_raise`.
- `runs._classify_run(run)` applies `run.worker_raise` (a parsed dict or None) and keeps
  the deterministic status in `run.engine_status`.
- The deterministic `classify` never returns a judge, worker or workflow status except
  STUCK from finish_reason loop/no_progress (engine-sourced).
"""
from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from subagent import runs, statuses
from subagent.statuses import EndStatus, apply_worker_raise, parse_worker_raise

E = EndStatus


def _raise(status="SPEC_GAP", evidence="plan says X, test says Y"):
    return {"raise": {"status": status, "evidence": evidence}}


# --- parse ---------------------------------------------------------------------

@pytest.mark.parametrize("status", ["SPEC_GAP", "STUCK", "ORACLE_SUSPECT"])
def test_valid_raise_parses(status):
    got = parse_worker_raise(_raise(status))
    assert got == {"status": E(status), "evidence": "plan says X, test says Y"}


@pytest.mark.parametrize("obj", [
    None, [], "SPEC_GAP", {}, {"raise": None}, {"raise": "SPEC_GAP"},
    _raise("ACCEPTED"), _raise("CHEAT_SUSPECTED"), _raise("NEEDS_RULING"), _raise("spec_gap"),
    _raise(evidence=""), _raise(evidence="   "), _raise(evidence=None), _raise(evidence=5),
    {"raise": {"status": 1, "evidence": "x"}},
])
def test_invalid_raise_is_none(obj):
    assert parse_worker_raise(obj) is None


def test_evidence_is_capped():
    got = parse_worker_raise(_raise(evidence="x" * 5000))
    assert got is not None and len(got["evidence"]) == statuses.EVIDENCE_MAX_CHARS == 2000


# --- apply -----------------------------------------------------------------------

RAISED = {"status": E.ORACLE_SUSPECT, "evidence": "e"}


@pytest.mark.parametrize("engine", [E.REJECTED_ORACLE, E.NO_EDIT])
def test_raise_replaces_failure_statuses(engine):
    assert apply_worker_raise(engine, RAISED) is E.ORACLE_SUSPECT


@pytest.mark.parametrize("engine", [
    E.ACCEPTED, E.STEP_CAP, E.BUDGET_CAP, E.TIME_CAP, E.CANCELLED, E.LANE_DEGRADED,
    E.LANE_CLOSED, E.VERIFY_MISCONFIGURED, E.LEASE_BUSY, E.STUCK,
])
def test_raise_never_overrides_other_statuses(engine):
    assert apply_worker_raise(engine, RAISED) is engine


def test_no_raise_keeps_engine():
    assert apply_worker_raise(E.REJECTED_ORACLE, None) is E.REJECTED_ORACLE


# --- reading the worker file -----------------------------------------------------

def _write(root: Path, payload) -> Path:
    d = root / ".subagent"
    d.mkdir(exist_ok=True)
    p = d / "result.json"
    p.write_text(payload if isinstance(payload, str) else json.dumps(payload))
    return p


def test_read_valid_file(tmp_path):
    _write(tmp_path, _raise("STUCK"))
    assert runs.read_worker_raise(tmp_path)["status"] is E.STUCK


def test_missing_or_bad_json_is_none(tmp_path):
    assert runs.read_worker_raise(tmp_path) is None
    _write(tmp_path, "{not json")
    assert runs.read_worker_raise(tmp_path) is None


def test_symlinked_file_is_not_followed(tmp_path):
    outside = tmp_path / "outside.json"
    outside.write_text(json.dumps(_raise()))
    (tmp_path / "ws" / ".subagent").mkdir(parents=True)
    os.symlink(outside, tmp_path / "ws" / ".subagent" / "result.json")
    assert runs.read_worker_raise(tmp_path / "ws") is None


def test_symlinked_state_dir_is_not_followed(tmp_path):
    real = tmp_path / "real"
    real.mkdir()
    (real / "result.json").write_text(json.dumps(_raise()))
    (tmp_path / "ws").mkdir()
    os.symlink(real, tmp_path / "ws" / ".subagent")
    assert runs.read_worker_raise(tmp_path / "ws") is None


def test_oversized_file_is_none(tmp_path):
    _write(tmp_path, json.dumps({**_raise(), "pad": "x" * 70000}))
    assert runs.read_worker_raise(tmp_path) is None


# --- run wiring ------------------------------------------------------------------

def _run(**kw):
    run = runs.Run(run_id="r", agent_id="a", prompt="p")
    for k, v in kw.items():
        setattr(run, k, v)
    return run


def test_classify_run_applies_raise_and_keeps_engine_status():
    from subagent.verify import VerificationResult
    run = _run(state="completed_unverified", finish_reason="completed", changed_files=1,
               verification_result=VerificationResult("./check.sh", False, "exited 1", 1),
               worker_raise={"status": E.SPEC_GAP, "evidence": "e"})
    assert runs._classify_run(run) is E.SPEC_GAP
    assert run.engine_status is E.REJECTED_ORACLE


def test_classify_run_without_raise():
    from subagent.verify import VerificationResult
    run = _run(state="completed", finish_reason="completed", changed_files=1,
               verification_result=VerificationResult("./check.sh", True, "ok", 0))
    assert runs._classify_run(run) is E.ACCEPTED
    assert run.engine_status is E.ACCEPTED


# --- classify stays deterministic --------------------------------------------------

def test_classify_never_returns_non_engine_statuses():
    non_engine = {s for s, src in statuses.SOURCES.items() if src != "deterministic"} - {E.STUCK}
    reasons = [None, "completed", "error", "auth", "refused", "no_lane", "lease_busy", "cancel",
               "steps", "loop", "no_progress", "violated_tests"]
    for state in ("completed", "completed_unverified", "failed", "cancelled"):
        for reason in reasons:
            for passed in (True, False, None):
                for changed in (0, 1, None):
                    got = statuses.classify(state=state, finish_reason=reason,
                                            verification_passed=passed,
                                            verification_exit_code=0 if passed else 1,
                                            changed_files=changed)
                    assert got not in non_engine
