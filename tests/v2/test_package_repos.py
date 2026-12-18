"""v2 SV-103: the owner lists repositories, not worktrees (`[vm] package_repos`).

Rule under test: a container run may use a workspace iff it is a linked git worktree (its `.git`
is a file, the path itself is not a symlink) that git itself lists for a repository named in
`[vm].package_repos`, i.e. its common git dir resolves to that repo's `.git` dir and
`git worktree list` of that repo includes it. `package_worktrees` keeps working as before.

Seams (public):
- `[vm].package_repos`: owner config layers only; `subagent.config.load(project_root=, extra=)`
  raises `ConfigError` for a project-layer setting (PROJECT_SAFE_KEYS stays unchanged) and for an
  entry that is not an absolute path or not a git repository (the message names `package_repos`).
- `Registry.from_settings(settings)` + `create_agent(...).delegate(...)`: the production path.
  Refusal is a FAILED run (or RegistryError at create_agent) with `worktree_is_main_checkout` or
  `worktree_not_registered` in the error; `lane_env.worker_runs()` stays empty (no worker spawned).
- A listed repo path is resolved (symlinks followed); a workspace path that is itself a symlink,
  or whose `.git` file names a gitdir git does not register, is refused.
Offline: the fake `container` CLI and fake claude from tests/v2/conftest.py; real `git`.
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from subagent import config
from subagent.runs import COMPLETED, FAILED, Registry, RegistryError
from tests.p3_driver.conftest import LANE, wait

from .conftest import git

REFUSALS = ("worktree_is_main_checkout", "worktree_not_registered")


def _repo(path: Path) -> Path:
    path.mkdir(parents=True)
    (path / "src").mkdir()
    (path / "src" / "app.py").write_text("VALUE = 1\n")
    git(path, "init", "-q", "-b", "main")
    git(path, "add", "-A")
    git(path, "commit", "-q", "-m", "init")
    return path


def _linked(repo: Path, dest: Path, branch: str) -> Path:
    git(repo, "worktree", "add", "-q", "-b", branch, str(dest))
    assert (dest / ".git").is_file()
    return dest


def _go(settings, workspace: Path):
    """Delegate once on the production registry; returns the run, or None if create refused."""
    reg = Registry.from_settings(settings, start_reaper=False)
    try:
        try:
            agent = reg.create_agent("v2", workspace, provider=LANE)
        except RegistryError as exc:
            return ("refused", str(exc))
        return wait(agent.delegate("do it", "true"))
    finally:
        reg.shutdown()


def _assert_refused(result, lane_env):
    if isinstance(result, tuple):
        assert any(r in result[1] for r in REFUSALS), result
    else:
        assert result.state == FAILED, (result.state, result.error)
        assert any(r in str(result.error) for r in REFUSALS), result.error
    assert lane_env.worker_runs() == [], "a worker was spawned for a refused workspace"


@pytest.fixture
def repos(home):
    main = _repo(home / "main")
    return main


def test_a_linked_worktree_of_a_listed_repo_runs_and_copies_out(
    make_lane_settings, lane_env, repos, home, worker_script
):
    wt = _linked(repos, home / "task-1", "t1")  # never listed itself
    worker_script('echo "VALUE = 2" > src/new.py')
    run = _go(make_lane_settings(vm={"package_repos": [str(repos)]}), wt)
    assert not isinstance(run, tuple) and run.state == COMPLETED, run
    assert len(lane_env.worker_runs()) == 1
    assert (wt / "src" / "new.py").read_text() == "VALUE = 2\n"


def test_two_worktrees_of_one_listed_repo_both_run(
    make_lane_settings, lane_env, repos, home, worker_script
):
    worker_script("true")
    settings = make_lane_settings(vm={"package_repos": [str(repos)]})
    for n in (1, 2):
        run = _go(settings, _linked(repos, home / f"task-{n}", f"t{n}"))
        assert run.state == COMPLETED, (n, run.state, run.error)


def test_the_main_checkout_of_a_listed_repo_is_refused(
    make_lane_settings, lane_env, repos
):
    _assert_refused(_go(make_lane_settings(vm={"package_repos": [str(repos)]}), repos), lane_env)
    assert not (repos / "src" / "new.py").exists()


def test_a_linked_worktree_of_an_unlisted_repo_is_refused(
    make_lane_settings, lane_env, repos, home
):
    other = _repo(home / "other")
    wt = _linked(other, home / "other-task", "o1")
    _assert_refused(_go(make_lane_settings(vm={"package_repos": [str(repos)]}), wt), lane_env)


def test_a_plain_directory_is_refused(make_lane_settings, lane_env, repos, home):
    plain = home / "plain"
    (plain / "src").mkdir(parents=True)
    _assert_refused(_go(make_lane_settings(vm={"package_repos": [str(repos)]}), plain), lane_env)


@pytest.mark.parametrize("target", ["missing-entry", "other-worktree-entry"])
def test_a_forged_gitdir_file_git_does_not_register_is_refused(
    make_lane_settings, lane_env, repos, home, target
):
    real = _linked(repos, home / "real", "real")
    fake = home / "fake"
    (fake / "src").mkdir(parents=True)
    entry = repos / ".git" / "worktrees" / ("nowhere" if target == "missing-entry" else "real")
    (fake / ".git").write_text(f"gitdir: {entry}\n")
    listed = git(repos, "worktree", "list", "--porcelain")
    assert str(fake) not in listed and str(real.resolve()) in listed  # git agrees it is forged
    _assert_refused(_go(make_lane_settings(vm={"package_repos": [str(repos)]}), fake), lane_env)


def test_a_workspace_that_is_a_symlink_to_a_listed_worktree_is_refused(
    make_lane_settings, lane_env, repos, home
):
    real = _linked(repos, home / "real", "real")
    link = home / "link"
    os.symlink(real, link)
    _assert_refused(_go(make_lane_settings(vm={"package_repos": [str(repos)]}), link), lane_env)


def test_a_listed_repo_given_through_a_symlink_is_resolved(
    make_lane_settings, lane_env, repos, home, worker_script
):
    wt = _linked(repos, home / "task", "t")
    alias = home / "main-alias"
    os.symlink(repos, alias)
    worker_script("true")
    run = _go(make_lane_settings(vm={"package_repos": [str(alias)]}), wt)
    assert not isinstance(run, tuple) and run.state == COMPLETED, run


def test_package_worktrees_still_works_and_combines_with_package_repos(
    make_lane_settings, lane_env, repos, home, worker_script
):
    worker_script("true")
    solo = _linked(repos, home / "solo", "solo")
    run = _go(make_lane_settings(vm={"package_worktrees": [str(solo)]}), solo)
    assert run.state == COMPLETED, (run.state, run.error)
    other = _repo(home / "other")
    both = make_lane_settings(vm={"package_worktrees": [str(solo)], "package_repos": [str(other)]})
    run = _go(both, _linked(other, home / "o-task", "o"))
    assert not isinstance(run, tuple) and run.state == COMPLETED, run


def test_package_repos_in_the_project_layer_is_refused(
    make_lane_settings, lane_env, repos, tmp_path
):
    make_lane_settings()
    project = tmp_path / "project"
    (project / ".subagent").mkdir(parents=True)
    (project / ".subagent" / "config.toml").write_text(
        f'[vm]\npackage_repos = ["{repos}"]\n'
    )
    assert "vm.package_repos" not in config.PROJECT_SAFE_KEYS
    with pytest.raises(config.ConfigError, match=r"package_repos.*owner-only|owner-only.*package_repos"):
        config.load(project_root=project, extra=tmp_path / "subagent.toml")


@pytest.mark.parametrize("value,hint", [
    (["relative/repo"], "absolute"),
    ([""], "absolute"),
    ("/abs/not/a/list", "list"),
])
def test_package_repos_entries_must_be_absolute_paths(make_lane_settings, lane_env, value, hint):
    with pytest.raises(config.ConfigError, match=rf"package_repos.*{hint}"):
        make_lane_settings(vm={"package_repos": value})


def test_package_repos_entries_must_be_git_repositories(
    make_lane_settings, lane_env, home, repos
):
    plain = home / "plain"
    plain.mkdir()
    for entry in (str(plain), str(home / "does-not-exist"), str(repos / "src")):
        with pytest.raises(config.ConfigError, match=r"package_repos.*(git|repositor)"):
            make_lane_settings(vm={"package_repos": [entry]})
    # a linked worktree is not a repository root to list either
    wt = _linked(repos, home / "wt", "wt")
    with pytest.raises(config.ConfigError, match=r"package_repos.*(git|repositor|main)"):
        make_lane_settings(vm={"package_repos": [str(wt)]})
