"""Regression tests for the r1 security review of e2a9b05d (v2 rows 5-8).

Written by the reviewer, not the builder. One section per finding; each names the finding
number of the review. Offline: the fake `container` CLI, fake claude and local git only.

Seams (public): `Registry...delegate(...)` on a container lane (`run_lane`) with the worker's
view recorded by `worker_script`; `subagent.staging.copy_in(src, dst, ...)`;
`AppleContainerBackend(cfg).copy_in(vm)`; `subagent.config.load` via `make_lane_settings`.

Not covered: a tracked `.git/` path (git itself refuses to index `.git` in any case, so it
cannot be planted); the owner's global `core.excludesFile` being dropped by the git listing
(whether it should count is a policy choice, not a defect a test can settle).
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest

from subagent import staging
from subagent.providers import base
from subagent.runs import COMPLETED, FAILED, Registry, RegistryError
from tests.conftest import KEEP_MISSING_ISOLATION
from tests.p2_isolation.conftest import backend, cfg, new_slot  # noqa: F401

from .conftest import (
    HOME_MARKER,
    UNTRACKED_MARKER,
    container_provider,
    git,
    run_lane,
)


def _commit(worktree: Path, files: dict[str, str]) -> None:
    for rel, text in files.items():
        path = worktree / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
    git(worktree, "add", "-f", "--", *files)
    git(worktree, "commit", "-q", "-m", "plant")


def _tree(root: Path) -> dict[str, str]:
    out: dict[str, str] = {}
    for path in root.rglob("*"):
        if path.is_symlink() or not path.is_file():
            continue
        out[path.relative_to(root).as_posix()] = path.read_text(errors="replace")
    return out


def _hits_body(marker: str) -> str:
    # The worker's own .subagent/ holds this script, which names the marker.
    return f'grep -rl --exclude-dir=.subagent -e "{marker}" . > "$SEEN/hits" 2>/dev/null; true'


def _hits(seen: Path) -> list[str]:
    path = seen / "hits"
    return path.read_text().split() if path.exists() else []


# ---- finding 1: the protected-test restore stages only baseline/tracked test files -------


def test_restore_never_stages_ignored_or_untracked_test_glob_files(
    make_lane_settings, lane_env, tmp_path, git_worktree, worker_script
):
    # tests/run.log is ignored (*.log); .venv/ is untracked. Both match **/tests/**.
    (git_worktree / "tests" / "run.log").write_text(f"{UNTRACKED_MARKER} ignored\n")
    venv = git_worktree / ".venv" / "lib" / "pkg" / "tests"
    venv.mkdir(parents=True)
    (venv / "t.py").write_text(f"# {UNTRACKED_MARKER} venv\n")
    worker_script()
    settings = make_lane_settings(provider=container_provider())
    check = (
        "test -f tests/test_app.py && test ! -e tests/run.log"
        " && test ! -e .venv/lib/pkg/tests/t.py"
    )
    run = run_lane(tmp_path, settings, git_worktree, verification=check)
    output = run.verification_result.output if run.verification_result else ""
    assert UNTRACKED_MARKER not in output
    assert run.state == COMPLETED, (
        "verification saw host files outside baseline/tracked in the volume",
        run.state, run.error, output,
    )


def test_an_untracked_symlink_under_a_test_glob_does_not_fail_the_run(
    make_lane_settings, lane_env, tmp_path, git_worktree, worker_script
):
    os.symlink("../src", git_worktree / "tests" / "data")
    worker_script()
    settings = make_lane_settings(provider=container_provider())
    run = run_lane(tmp_path, settings, git_worktree, verification="test -f tests/test_app.py")
    assert run.state == COMPLETED, (run.state, run.error)


# ---- finding 2: copy-in never follows a symlinked parent folder out of the worktree ------


def _symlink_parent(git_worktree: Path, home: Path) -> None:
    # Tracked docs/notes.txt; then docs/ becomes a link to a folder outside the worktree
    # holding a file of the same name.
    _commit(git_worktree, {"docs/notes.txt": "tracked docs\n"})
    (git_worktree / "docs" / "notes.txt").unlink()
    (git_worktree / "docs").rmdir()
    os.symlink(home / "Documents" / "other-project", git_worktree / "docs")


def test_copy_in_does_not_follow_a_symlinked_parent_folder(git_worktree, home, tmp_path):
    _symlink_parent(git_worktree, home)
    dst = tmp_path / "stage"
    dst.mkdir()
    try:
        staging.copy_in(git_worktree, dst, tracked_only=True)
    except staging.StagingError:
        return  # refusing the copy is fail-closed and acceptable
    assert "src/app.py" in _tree(dst), "the copy saw nothing"
    leaked = [rel for rel, text in _tree(dst).items() if HOME_MARKER in text]
    assert leaked == [], f"outside content copied through a symlinked folder: {leaked}"


def test_the_worker_never_sees_content_behind_a_symlinked_parent_folder(
    make_lane_settings, lane_env, tmp_path, git_worktree, home, worker_script
):
    _symlink_parent(git_worktree, home)
    seen = worker_script(_hits_body(HOME_MARKER))
    settings = make_lane_settings(provider=container_provider())
    run = run_lane(tmp_path, settings, git_worktree)
    if run.state != FAILED:
        assert "src/app.py" in (seen / "files").read_text(), "the capture saw nothing"
    assert _hits(seen) == [], f"worker read outside content: {_hits(seen)}"


# ---- finding 3: tracked files under .subagent/ (any case, any depth) never reach the worker


@pytest.mark.parametrize("rel", [
    ".subagent/owner.json",
    ".Subagent/owner.json",
    "pkg/.SUBAGENT/owner.json",
])
def test_tracked_subagent_state_is_never_copied_in(git_worktree, tmp_path, rel):
    _commit(git_worktree, {rel: f'{{"m": "{UNTRACKED_MARKER}"}}\n'})
    assert rel in git(git_worktree, "ls-files").split(), "the plant is not tracked"
    dst = tmp_path / "stage"
    dst.mkdir()
    staging.copy_in(git_worktree, dst, tracked_only=True)
    tree = _tree(dst)
    assert "src/app.py" in tree, "the copy saw nothing"
    bad = [r for r in tree if any(p.casefold() == ".subagent" for p in r.split("/"))]
    assert bad == [], f"tracked .subagent state reached the worker copy: {bad}"


# ---- finding 4: DEFAULT_EXCLUDES and the caller's exclude still apply when tracked-only ----

# Plain content, not secret-shaped: the secret scanner must not be what keeps them out.
EXCLUDED_TRACKED = {
    ".env": f"plain = {UNTRACKED_MARKER}\n",
    "deploy/server.pem": f"plain {UNTRACKED_MARKER}\n",
    "config/credentials.json": f'{{"plain": "{UNTRACKED_MARKER}"}}\n',
    ".netrc": f"plain {UNTRACKED_MARKER}\n",
}


def test_default_excludes_apply_to_tracked_files(
    make_lane_settings, lane_env, tmp_path, git_worktree, worker_script
):
    _commit(git_worktree, EXCLUDED_TRACKED)
    seen = worker_script(_hits_body(UNTRACKED_MARKER))
    settings = make_lane_settings(provider=container_provider())
    run = run_lane(tmp_path, settings, git_worktree)
    assert run.state == COMPLETED, (run.state, run.error)
    files = set((seen / "files").read_text().split())
    assert "src/app.py" in files, "the capture saw nothing"
    assert files & set(EXCLUDED_TRACKED) == set(), files & set(EXCLUDED_TRACKED)
    assert _hits(seen) == []


def test_the_callers_exclude_applies_in_tracked_only_mode(git_worktree, tmp_path):
    _commit(git_worktree, {"private/plan.txt": "private plan\n"})
    dst = tmp_path / "stage"
    dst.mkdir()
    staging.copy_in(git_worktree, dst, tracked_only=True, exclude=("private/",))
    tree = _tree(dst)
    assert "src/app.py" in tree, "the copy saw nothing"
    assert "private/plan.txt" not in tree


# ---- finding 5: the git listing never runs a repository-configured fsmonitor -------------


def test_the_tracked_listing_does_not_run_core_fsmonitor(git_worktree, home, tmp_path):
    fired = tmp_path / "FSMONITOR_FIRED"
    hook = tmp_path / "fsmonitor.sh"
    hook.write_text(f"#!/bin/sh\ntouch '{fired}'\nexit 1\n")
    hook.chmod(0o755)
    git(home / "main", "config", "core.fsmonitor", str(hook))
    (git_worktree / "notes.txt").write_text("untracked\n")
    dst = tmp_path / "stage"
    dst.mkdir()
    staging.copy_in(git_worktree, dst, tracked_only=True, allow=("notes.txt",))
    assert not fired.exists(), "copy-in ran a command from the repository's git config"


# ---- finding 6: tracked-only is the default, even for a backend without a registry -------


def test_a_backend_without_a_registry_still_copies_tracked_files_only(
    backend, worktree  # noqa: F811
):
    (worktree / "notes.txt").write_text(f"{UNTRACKED_MARKER}\n")
    (worktree / "src" / "scratch.py").write_text(f"# {UNTRACKED_MARKER}\n")
    assert backend.worktrees is None
    vm = new_slot(backend, worktree)
    manifest = backend.copy_in(vm)
    assert "src/a.py" in set(manifest), "the copy saw nothing"
    assert {"notes.txt", "src/scratch.py"} & set(manifest) == set(), set(manifest)


def test_staging_copy_in_defaults_to_tracked_only(git_worktree, tmp_path):
    (git_worktree / "notes.txt").write_text(f"{UNTRACKED_MARKER}\n")
    dst = tmp_path / "stage"
    dst.mkdir()
    staging.copy_in(git_worktree, dst)
    tree = _tree(dst)
    assert "src/app.py" in tree, "the copy saw nothing"
    assert "notes.txt" not in tree


# ---- finding 7: a `.running` path part never lands; an ordinary `*.running` name does ----


def test_running_marker_parts_are_refused_and_ordinary_names_land(
    make_lane_settings, lane_env, tmp_path, git_worktree, worker_script
):
    worker_script(
        "mkdir -p .running sub/.running && echo forged > .running/x"
        " && echo forged > sub/.running/y && echo keep > notes.running"
    )
    settings = make_lane_settings(provider=container_provider())
    run = run_lane(tmp_path, settings, git_worktree)
    assert run.state == COMPLETED, (run.state, run.error)
    assert not (git_worktree / ".running").exists(), ".running/x landed on the host"
    assert not (git_worktree / "sub" / ".running").exists(), "sub/.running/y landed"
    assert (git_worktree / "notes.running").exists(), "an ordinary *.running file was refused"
    assert (git_worktree / "notes.running").read_text() == "keep\n"


# ---- finding 8: codex and grok refused with no isolation key, loaded through config.load --


def _fake_bin(tmp_path: Path, name: str) -> str:
    path = tmp_path / "bin-r1" / name
    path.parent.mkdir(exist_ok=True)
    path.write_text(f"#!{sys.executable}\nimport sys\nsys.exit(0)\n")
    path.chmod(0o755)
    return str(path)


@pytest.mark.parametrize("driver", ["codex", "grok"])
def test_codex_and_grok_with_no_isolation_key_are_refused(
    make_lane_settings, lane_env, tmp_path, monkeypatch, driver
):
    started: list = []

    def start(self, *a, **k):
        started.append(getattr(self, "argv", None))
        raise AssertionError("a child process was started for a refused driver")

    monkeypatch.setattr(base.Process, "_start", start)
    table = {"driver": driver, "binary": _fake_bin(tmp_path, driver),
             KEEP_MISSING_ISOLATION: True}
    settings = make_lane_settings(providers={driver: table})
    cfg_ = settings.provider(driver)
    assert "isolation" not in cfg_.extra, "the fixture added an isolation key"
    reg = Registry(settings, start_reaper=False)
    try:
        with pytest.raises(RegistryError):
            reg.create_agent("t", tmp_path, provider=driver, fallback="none")
    finally:
        reg.shutdown()
    assert started == []
