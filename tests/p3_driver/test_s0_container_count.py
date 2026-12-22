"""S0 step 1 finding F1: on a container lane, files the CHECK writes are not worker edits.

The changed-file count must be taken at the same point as on the host lane: after the
worker, before verification (wiki/status/s0/findings-step1.md F1).
"""
from __future__ import annotations

from subagent.statuses import EndStatus

from .test_container_run import go


def test_no_edit_worker_with_a_check_that_writes_files_is_no_edit(
    make_lane_settings, lane_env, tmp_path, worktree
):
    (tmp_path / "idle.sh").write_text("true\n")
    lane_env.scenario(claude_script=str(tmp_path / "idle.sh"))
    run, _ = go(tmp_path, make_lane_settings(), worktree, "sh -c 'echo x > check_output.txt; exit 1'")
    assert run.changed_files == 0
    assert run.end_status is EndStatus.NO_EDIT


def test_worker_edit_counts_once_and_check_output_does_not(
    make_lane_settings, lane_env, tmp_path, worktree
):
    run, _ = go(tmp_path, make_lane_settings(), worktree, "sh -c 'echo x > check_output.txt; exit 1'")
    assert run.changed_files == 1  # src/new.py from the default scenario only
    assert run.end_status is EndStatus.REJECTED_ORACLE
