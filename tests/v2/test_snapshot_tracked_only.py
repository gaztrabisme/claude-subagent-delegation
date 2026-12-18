"""v2 row 7, SV-97: the worker's copy holds exactly `git ls-files` plus a declared allowlist.

Goal wiki/goals/2026-12-19-v2.md row 7. Content scanning cannot catch a secret under an
arbitrary name, so the copy into the worker is limited by what git tracks: the files
`git ls-files` lists for the package worktree (index included, so a staged new file counts),
plus paths the owner declares. Untracked files, ignored files and files inside a nested
repository never reach the worker, whatever their name. The copy-in must not delete or alter
those host files either.

Seams (public):
- `Registry...delegate(...)` on a container lane with the fake `container` CLI, and the
  worker's own view of /workspace recorded by `worker_script` (tests/v2/conftest.py)
- new interface: `[vm] copy_in_allow = ["<glob>", ...]` in an owner config layer
  (`VmConfig.copy_in_allow: tuple[str, ...] = ()`), globs relative to the worktree root.
  An untracked, non-ignored file that matches is copied in; nothing else untracked is.
  `[vm]` is owner-only already (SV-95), so a project layer cannot widen it.
"""

from __future__ import annotations

from dataclasses import fields

from subagent.runs import COMPLETED
from subagent.vm import VmConfig

from .conftest import UNTRACKED_MARKER, container_provider, git, run_lane

PLANTED = {
    ".env": f"TOKEN={UNTRACKED_MARKER}\n",
    "secrets.local": f"{UNTRACKED_MARKER} local\n",
    "notes/todo.txt": f"{UNTRACKED_MARKER} todo\n",
    "creds.json": f'{{"k": "{UNTRACKED_MARKER}"}}\n',  # ignored by .gitignore
    "src/debug.log": f"{UNTRACKED_MARKER} log\n",  # ignored by *.log
    "build/out.txt": f"{UNTRACKED_MARKER} build\n",  # ignored directory
}


def _plant(worktree):
    for rel, text in PLANTED.items():
        path = worktree / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
    nested = worktree / "vendor" / "inner"
    nested.mkdir(parents=True)
    (nested / "inner.txt").write_text(f"{UNTRACKED_MARKER} nested\n")
    git(nested, "init", "-q")
    git(nested, "add", "-A")
    git(nested, "commit", "-q", "-m", "inner")
    # Staged but not committed: in the index, so `git ls-files` lists it.
    (worktree / "src" / "staged.py").write_text("STAGED = 1\n")
    git(worktree, "add", "src/staged.py")


def _go(make_lane_settings, tmp_path, worktree, vm=None):
    settings = make_lane_settings(provider=container_provider(), vm=vm)
    run = run_lane(tmp_path, settings, worktree)
    assert run.state == COMPLETED, (run.state, run.error)


def _require_allowlist_interface():
    names = {item.name for item in fields(VmConfig)}
    assert "copy_in_allow" in names, "missing interface: VmConfig.copy_in_allow ([vm] key)"


def _seen_files(seen) -> set[str]:
    return set((seen / "files").read_text().split())


def test_the_worker_sees_exactly_the_tracked_files(
    make_lane_settings, lane_env, tmp_path, git_worktree, worker_script
):
    _plant(git_worktree)
    tracked = set(git(git_worktree, "ls-files").split())
    assert "src/staged.py" in tracked and "secrets.local" not in tracked
    seen = worker_script()
    _go(make_lane_settings, tmp_path, git_worktree)
    files = _seen_files(seen)
    assert files - tracked == set(), f"untracked files reached the worker: {files - tracked}"
    assert files == tracked


def test_no_untracked_ignored_or_nested_content_reaches_the_worker(
    make_lane_settings, lane_env, tmp_path, git_worktree, worker_script
):
    _plant(git_worktree)
    seen = worker_script()
    _go(make_lane_settings, tmp_path, git_worktree)
    assert "VALUE = 1" in (seen / "content").read_text(), "the capture saw nothing"
    assert UNTRACKED_MARKER not in (seen / "content").read_text(errors="replace")
    for path in (lane_env.state / "volumes").rglob("*"):
        if path.is_file() and not path.is_symlink():
            assert UNTRACKED_MARKER not in path.read_text(errors="replace"), path


def test_the_host_keeps_its_untracked_files_after_the_run(
    make_lane_settings, lane_env, tmp_path, git_worktree, worker_script
):
    _plant(git_worktree)
    worker_script()
    _go(make_lane_settings, tmp_path, git_worktree)
    for rel, text in PLANTED.items():
        assert (git_worktree / rel).read_text() == text, f"{rel} changed on the host"
    assert (git_worktree / "vendor" / "inner" / "inner.txt").exists()


def test_the_declared_allowlist_adds_only_what_it_names(
    make_lane_settings, lane_env, tmp_path, git_worktree, worker_script
):
    _require_allowlist_interface()
    _plant(git_worktree)
    tracked = set(git(git_worktree, "ls-files").split())
    seen = worker_script()
    _go(make_lane_settings, tmp_path, git_worktree, vm={"copy_in_allow": ["notes/*.txt"]})
    files = _seen_files(seen)
    assert files == tracked | {"notes/todo.txt"}, files ^ (tracked | {"notes/todo.txt"})


def test_the_allowlist_cannot_reach_outside_the_worktree_or_into_git_state(
    make_lane_settings, lane_env, tmp_path, git_worktree, home, worker_script
):
    _require_allowlist_interface()
    _plant(git_worktree)
    tracked = set(git(git_worktree, "ls-files").split())
    seen = worker_script()
    allow = ["../*", str(home / ".ssh" / "*"), ".git/**", ".subagent/**"]
    try:
        _go(make_lane_settings, tmp_path, git_worktree, vm={"copy_in_allow": allow})
    except Exception as exc:  # refusing the entries outright is also acceptable
        assert "copy_in_allow" in str(exc) and "unknown key" not in str(exc), exc
        return
    assert _seen_files(seen) == tracked
