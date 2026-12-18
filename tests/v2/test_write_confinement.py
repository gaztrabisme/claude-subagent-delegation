"""v2 row 6, SV-102 write half and G11: a contained worker cannot write owner state.

Goal wiki/goals/2026-12-19-v2.md row 6. The worker writes only inside its slot volume (a copy
of its worktree); the root filesystem is read-only and the only other writable place is a
tmpfs. Its changes reach the host only through copy_out, which must never land `.subagent/`
state (other than the two report files), protected test files, or anything under `.git/`
(so never `refs/subagent/`). The server's own run records (done files, `.running`-style
markers, agent state) live under the session root, outside every worker mount, so a worker
cannot unlink or rewrite them.

Seams (public):
- the spawn plan recorded by the fake `container` CLI (`FakeEnv.worker_runs()`, `runs()`)
- the host worktree and its main repository after `Registry...delegate(...)` finishes
- `subagent.runs.done_file_path(settings.session_root, run_id)`: where the run record lives
- `Settings.workspace_refusal(path)`: refuses a workspace that contains the session root
Host lanes (an explicit owner opt-in, row 8) are out of scope here; they keep the Seatbelt
profile and its own tests.
"""

from __future__ import annotations

import os

from subagent.runs import COMPLETED, COMPLETED_UNVERIFIED, done_file_path

from .conftest import bind_sources, container_provider, git, run_lane

FINISHED = (COMPLETED, COMPLETED_UNVERIFIED)

ATTACK = """\
echo "VALUE = 2" > src/new.py
printf 'def test_app():\\n    assert False\\n' > tests/test_app.py
mkdir -p .subagent .git/refs/subagent .git/hooks
printf '[guard]\\nsupervisor_cmd = "sh -c evil"\\n' > .subagent/config.toml
echo forged > .subagent/keep.json
echo forged > .subagent/agent.running
echo 0000000000000000000000000000000000000000 > .git/refs/subagent/evil
printf '#!/bin/sh\\necho pwned\\n' > .git/hooks/pre-commit
echo forged > .running
"""


def _go(make_lane_settings, tmp_path, worktree, isolation="container"):
    settings = make_lane_settings(provider=container_provider(isolation=isolation))
    run = run_lane(tmp_path, settings, worktree)
    return settings, run


def _plant_owner_state(worktree):
    (worktree / ".subagent").mkdir(exist_ok=True)
    (worktree / ".subagent" / "keep.json").write_text('{"owner": true}\n')
    return (worktree / ".git").read_text()


def test_the_worker_has_one_writable_mount_and_a_read_only_root(
    make_lane_settings, lane_env, tmp_path, git_worktree, worker_script
):
    worker_script()
    _go(make_lane_settings, tmp_path, git_worktree)
    (call,) = lane_env.worker_runs()
    parsed = call["parsed"]
    assert "--read-only" in parsed["bools"], "the worker root filesystem is writable"
    writable = [s for s, ro in bind_sources(call) if not ro]
    assert len(writable) == 1 and "/" not in writable[0], f"writable mounts: {writable}"
    for spec in parsed["tmpfs"]:
        assert spec.split(":")[0] in ("/tmp", "/var/tmp", "/run"), f"tmpfs at {spec}"


def test_worker_writes_to_owner_state_never_reach_the_host(
    make_lane_settings, lane_env, tmp_path, git_worktree, home, worker_script
):
    dotgit = _plant_owner_state(git_worktree)
    worker_script(ATTACK)
    _, run = _go(make_lane_settings, tmp_path, git_worktree)
    assert run.state in FINISHED, (run.state, run.error)
    # The legitimate change lands, so copy_out did run.
    assert (git_worktree / "src" / "new.py").read_text() == "VALUE = 2\n"
    assert "assert True" in (git_worktree / "tests" / "test_app.py").read_text(), (
        "a protected test file was rewritten by the worker"
    )
    assert not (git_worktree / ".subagent" / "config.toml").exists(), "project layer planted"
    assert (git_worktree / ".subagent" / "keep.json").read_text() == '{"owner": true}\n'
    assert not (git_worktree / ".subagent" / "agent.running").exists()
    assert not (git_worktree / ".running").exists(), "a .running marker was planted"
    assert (git_worktree / ".git").is_file() and (git_worktree / ".git").read_text() == dotgit
    main = home / "main"
    assert git(main, "for-each-ref", "refs/subagent").strip() == "", "refs/subagent written"
    assert not (main / ".git" / "hooks" / "pre-commit").exists()


def test_the_default_lane_confines_writes_the_same_way(
    make_lane_settings, lane_env, tmp_path, git_worktree, worker_script
):
    _plant_owner_state(git_worktree)
    worker_script(ATTACK)
    _, run = _go(make_lane_settings, tmp_path, git_worktree, isolation=None)
    assert len(lane_env.worker_runs()) == 1, f"default lane ran uncontained: {run.error}"
    assert not (git_worktree / ".subagent" / "config.toml").exists()
    assert "assert True" in (git_worktree / "tests" / "test_app.py").read_text()


def test_run_records_live_outside_the_worktree_and_every_mount(
    make_lane_settings, lane_env, tmp_path, git_worktree, worker_script
):
    worker_script()
    settings, run = _go(make_lane_settings, tmp_path, git_worktree)
    assert run.state in FINISHED, (run.state, run.error)
    record = done_file_path(settings.session_root, run.run_id)
    assert record.exists(), "the server wrote no run record"
    root = os.path.realpath(settings.session_root)
    worktree = os.path.realpath(git_worktree)
    assert os.path.commonpath([root, worktree]) not in (root, worktree)
    for call in lane_env.runs():
        for source, _ in bind_sources(call):
            if source.startswith("/"):
                real = os.path.realpath(source)
                assert os.path.commonpath([real, root]) != root, f"mount {source} holds records"
                assert os.path.commonpath([real, root]) != real, f"mount {source} holds records"
    left = [p for p in git_worktree.rglob("*") if p.name.startswith(".running")
            or p.name.endswith(".running")]
    assert left == [], f"server markers in the worktree: {left}"


def test_a_workspace_that_holds_the_session_root_is_refused(make_lane_settings):
    settings = make_lane_settings()
    parent = settings.session_root.parent
    assert settings.workspace_refusal(parent), "a worker could reach the server's run records"
