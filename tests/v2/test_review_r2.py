"""Regression tests for the r2 re-review of the fixes to e2a9b05d (v2 rows 5-7).

Written by the reviewer, not the builder. Offline: fake `container` CLI and local git only.

Gap A: the protected-test restore must not put back tracked files that copy-in excludes
(DEFAULT_EXCLUDES), so verification never runs with them in the volume.
Gap B: copy-in refuses any tracked path whose parent folder is a symlink on disk, wherever
the link points (into .git/, .subagent/, an ignored folder or another tracked folder).
Gap C (a race between the containment check and the open) is not pinned: it needs a
concurrent swap that cannot be made deterministic offline.
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from subagent import staging
from subagent.runs import COMPLETED

from .conftest import UNTRACKED_MARKER, container_provider, git, run_lane

# ---- gap A: excluded tracked test files are never restored into the volume ---------------

# Plain content, not secret-shaped: the secret scanner must not be what keeps them out.
EXCLUDED_TESTS = {
    "tests/.env": f"plain = {UNTRACKED_MARKER}\n",
    "tests/fx/server.pem": f"plain {UNTRACKED_MARKER}\n",
}


def test_restore_never_puts_back_excluded_tracked_test_files(
    make_lane_settings, lane_env, tmp_path, git_worktree, worker_script
):
    for rel, text in EXCLUDED_TESTS.items():
        path = git_worktree / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
    git(git_worktree, "add", "-f", "--", *EXCLUDED_TESTS)
    git(git_worktree, "commit", "-q", "-m", "plant")
    worker_script()
    settings = make_lane_settings(provider=container_provider())
    check = (
        "test -f tests/test_app.py && test ! -e tests/.env"
        " && test ! -e tests/fx/server.pem"
    )
    run = run_lane(tmp_path, settings, git_worktree, verification=check)
    output = run.verification_result.output if run.verification_result else ""
    assert UNTRACKED_MARKER not in output
    assert run.state == COMPLETED, (
        "an excluded tracked test file was in the volume at verification",
        run.state, run.error, output,
    )


# ---- gap B: a symlinked parent folder is refused wherever it points ----------------------


@pytest.fixture
def repo(tmp_path) -> Path:
    """A plain (non-linked) repo, so `.git` is a real folder a link can point into."""
    root = tmp_path / "repo"
    (root / "docs").mkdir(parents=True)
    (root / "src").mkdir()
    (root / "src" / "app.py").write_text("VALUE = 1\n")
    (root / "src" / "config").write_text("tracked src config\n")
    (root / "docs" / "config").write_text("tracked docs config\n")
    (root / ".gitignore").write_text("build/\n")
    git(root, "init", "-q", "-b", "main")
    git(root, "add", "-A")
    git(root, "commit", "-q", "-m", "init")
    (root / ".subagent").mkdir()
    (root / ".subagent" / "config").write_text(f"{UNTRACKED_MARKER} subagent\n")
    (root / "build").mkdir()
    (root / "build" / "config").write_text(f"{UNTRACKED_MARKER} ignored\n")
    return root


@pytest.mark.parametrize("target", [".git", ".subagent", "build", "src"])
def test_a_tracked_path_under_a_symlinked_parent_folder_is_never_copied(
    repo, tmp_path, target
):
    (repo / "docs" / "config").unlink()
    (repo / "docs").rmdir()
    os.symlink(target, repo / "docs")
    assert (repo / "docs" / "config").is_file(), "the link does not resolve"
    assert "docs/config" in git(repo, "ls-files").split()
    dst = tmp_path / "stage"
    dst.mkdir()
    try:
        manifest = staging.copy_in(repo, dst, tracked_only=True)
    except staging.StagingError:
        return  # refusing the whole copy is fail-closed and acceptable
    assert "src/app.py" in set(manifest), "the copy saw nothing"
    assert "docs/config" not in set(manifest), f"copied through docs -> {target}"
    assert not (dst / "docs" / "config").exists(), f"copied through docs -> {target}"
