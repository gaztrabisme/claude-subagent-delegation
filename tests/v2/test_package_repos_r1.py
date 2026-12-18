"""Reviewer regression tests for the r1 review of `[vm] package_repos` (0dbcd91a).

Written by the reviewer, not the builder. Offline: fake `container` CLI, fake claude, real git.

(a) `git worktree list --porcelain` without `-z` prints a worktree path raw, so a path holding
    a newline can inject a `worktree <path>` record; a plain folder at the injected path with a
    `.git` file naming a real admin entry must still be refused.
(b) availability: a listed repo that disappears after the config was loaded must not break
    other lanes; container runs that would need it refuse (fail closed).

Not pinned: the "prunable entry" case from the review. Once a folder exists again at the
stale path with a matching `.git` file, git itself no longer reports the entry as prunable;
it is a valid worktree by git's own rules, so there is nothing distinct to refuse. Also not
pinned: a listed repo missing at load time; the locked tests/v2/test_package_repos.py requires
that to raise ConfigError, so changing it needs a test change request.
"""

from __future__ import annotations

import os
from pathlib import Path

from subagent.runs import COMPLETED

from .conftest import git
from .test_package_repos import _assert_refused, _go, _linked, _repo


def test_a_newline_injected_worktree_record_does_not_admit_a_forged_folder(
    make_lane_settings, lane_env, home, worker_script
):
    repos = _repo(home / "main")
    evil = home / "evil"
    tricky = home / f"wt\nworktree {evil}"
    git(repos, "worktree", "add", "-q", "-b", "tricky", str(tricky))
    entry = next(p for p in (repos / ".git" / "worktrees").iterdir())
    (evil / "src").mkdir(parents=True)
    (evil / ".git").write_text(f"gitdir: {entry}\n")
    listed = git(repos, "worktree", "list", "--porcelain")
    assert f"\nworktree {evil}\n" in listed, "this git does not print the path raw"
    worker_script("true")
    result = _go(make_lane_settings(vm={"package_repos": [str(repos)]}), evil)
    _assert_refused(result, lane_env)


def test_a_listed_repo_that_disappears_refuses_its_worktrees_and_spares_other_lanes(
    make_lane_settings, lane_env, home, worker_script
):
    gone = _repo(home / "gone")
    gone_task = _linked(gone, home / "gone-task", "g")
    other = _repo(home / "other")
    solo = _linked(other, home / "solo", "solo")
    worker_script("true")
    settings = make_lane_settings(
        vm={"package_repos": [str(gone)], "package_worktrees": [str(solo)]}
    )
    os.rename(gone, home / "gone-moved")  # the listed repo moves away after load
    assert not Path(gone).exists()
    # Refusal first: _assert_refused requires that no worker has run at all.
    _assert_refused(_go(settings, gone_task), lane_env)
    run = _go(settings, solo)
    assert not isinstance(run, tuple) and run.state == COMPLETED, run
