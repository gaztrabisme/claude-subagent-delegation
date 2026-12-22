"""S0 step 1, review round 1 (wiki/status/s0/findings-step1.md): F2-F5 contract.

F1 (container count after verify) is checked in tests/s0_step1/test_container_count.py.
"""
from __future__ import annotations

import os
from pathlib import Path

from subagent import runs
from subagent.statuses import EndStatus, classify


def _c(**kw):
    base = {"state": "completed", "finish_reason": "completed", "verification_passed": True,
            "verification_exit_code": 0, "changed_files": 1}
    base.update(kw)
    return classify(**base)


# --- F2: a check refused before it ran is not an oracle rejection ---------------

def test_blocked_check_is_verify_misconfigured():
    assert _c(state="completed_unverified", verification_passed=False,
              verification_exit_code=None, verification_blocked=True) is EndStatus.VERIFY_MISCONFIGURED


def test_blocked_check_with_no_edit_is_still_verify_misconfigured():
    assert _c(state="completed_unverified", verification_passed=False, verification_exit_code=None,
              verification_blocked=True, changed_files=0) is EndStatus.VERIFY_MISCONFIGURED


def test_verification_blocked_defaults_to_false():
    assert _c(state="completed_unverified", verification_passed=False,
              verification_exit_code=1) is EndStatus.REJECTED_ORACLE


# --- F3: state is a fallback for terminal non-success endings -------------------

def test_cancelled_state_with_completed_reason_is_cancelled_not_accepted():
    assert _c(state="cancelled", finish_reason="completed") is EndStatus.CANCELLED


def test_cancelled_state_with_no_reason_is_cancelled():
    assert _c(state="cancelled", finish_reason=None) is EndStatus.CANCELLED


def test_failed_state_with_completed_reason_is_never_accepted():
    assert _c(state="failed", finish_reason="completed") is not EndStatus.ACCEPTED


# --- F4: same-size edits within mtime resolution are seen -----------------------

def test_same_size_same_mtime_edit_is_counted(tmp_path: Path):
    f = tmp_path / "a.txt"
    f.write_text("aaaa\n")
    st = f.stat()
    before = runs._snapshot_workspace(tmp_path)
    f.write_text("bbbb\n")
    os.utime(f, ns=(st.st_atime_ns, st.st_mtime_ns))
    after = runs._snapshot_workspace(tmp_path)
    assert runs._changed_file_count(before, after) == 1


# --- F5: the walk is capped; over the cap the count is unknown -----------------

def test_snapshot_over_the_entry_cap_is_unknown(tmp_path: Path, monkeypatch):
    for i in range(12):
        (tmp_path / f"f{i}.txt").write_text("x")
    monkeypatch.setattr(runs, "_SNAPSHOT_MAX_ENTRIES", 10)
    assert runs._snapshot_workspace(tmp_path) is None


def test_unknown_snapshot_never_yields_no_edit():
    assert runs._changed_file_count(None, {}) is None
    assert _c(state="completed_unverified", verification_passed=False,
              verification_exit_code=1, changed_files=None) is EndStatus.REJECTED_ORACLE


def test_snapshot_skips_dot_git_and_dot_subagent(tmp_path: Path):
    (tmp_path / ".git").mkdir()
    (tmp_path / ".git" / "x").write_text("1")
    (tmp_path / ".subagent").mkdir()
    (tmp_path / ".subagent" / "result.json").write_text("{}")
    (tmp_path / "a.txt").write_text("a")
    snap = runs._snapshot_workspace(tmp_path)
    assert snap is not None and set(snap) == {"a.txt"}
