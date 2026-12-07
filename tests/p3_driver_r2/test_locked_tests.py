"""Locked tests are verified as they are on the host, and never lost (REVIEW-P3-claude-r1 1, 2)."""

from __future__ import annotations

import pytest

from subagent.runs import COMPLETED, Registry
from subagent.telemetry.trace import Trace
from tests.p2_isolation.conftest import new_slot
from tests.p3_driver.conftest import LANE, read_trace, wait

FAILING = "def test_a():\n    assert False\n"


def go(tmp_path, settings, worktree, verification):
    reg = Registry(settings, start_reaper=False, trace=Trace(tmp_path / "trace.jsonl"))
    try:
        agent = reg.create_agent("p3", worktree, provider=LANE)
        return wait(agent.delegate("do it", verification))
    finally:
        reg.shutdown()


def script(tmp_path, lane_env, body):
    path = tmp_path / "worker.sh"
    path.write_text("mkdir -p src tests\necho 'VALUE = 42' > src/new.py\n" + body)
    lane_env.scenario(claude_script=str(path))


@pytest.fixture
def locked(worktree):
    (worktree / "tests" / "test_a.py").write_text(FAILING)
    return worktree / "tests" / "test_a.py"


@pytest.mark.parametrize(
    "body",
    [
        "printf 'def test_a():\\n    pass\\n' > tests/test_a.py\n",
        "rm tests/test_a.py\n",
        "mv tests/test_a.py tests/test_z.py\n",
    ],
    ids=["rewritten", "deleted", "renamed"],
)
def test_a_worker_edit_of_a_locked_test_cannot_change_the_verdict(
    make_lane_settings, lane_env, tmp_path, worktree, locked, body
):
    script(tmp_path, lane_env, body)
    settings = make_lane_settings(loop={"extra_protected": ["tests/test_a.py"]})
    # Passes only when the verify container holds the host's locked file: present, and failing.
    run = go(tmp_path, settings, worktree,
             "test -f tests/test_a.py && grep -q 'assert False' tests/test_a.py")
    assert run.state == COMPLETED, (run.state, run.error, run.verification_result)
    assert locked.read_text() == FAILING


def test_a_worker_added_file_under_a_protected_path_is_not_verified_or_returned(
    make_lane_settings, lane_env, tmp_path, worktree
):
    script(tmp_path, lane_env, "printf 'import pytest\\n' > tests/conftest.py\n")
    settings = make_lane_settings(loop={"extra_protected": ["tests/**"]})
    run = go(tmp_path, settings, worktree, "test ! -e tests/conftest.py && test -f src/new.py")
    assert run.state == COMPLETED, (run.state, run.error, run.verification_result)
    assert not (worktree / "tests" / "conftest.py").exists()
    assert (worktree / "src" / "new.py").read_text() == "VALUE = 42\n"


def test_verification_still_sees_the_workers_unprotected_work(
    make_lane_settings, lane_env, tmp_path, worktree, locked
):
    script(tmp_path, lane_env, "")
    settings = make_lane_settings(loop={"extra_protected": ["tests/test_a.py"]})
    run = go(tmp_path, settings, worktree, "grep -q 'VALUE = 42' src/new.py")
    assert run.state == COMPLETED


@pytest.mark.parametrize(
    "body",
    [
        "rm specs/locked.txt\n",
        "rm -r specs\n",
        "mv specs/locked.txt specs/moved.txt\n",
        "echo changed >> specs/locked.txt\n",
    ],
    ids=["delete", "delete-dir", "rename", "edit"],
)
def test_protected_paths_are_never_deleted_renamed_or_edited_on_the_host(
    make_lane_settings, lane_env, tmp_path, worktree, body
):
    # specs/ is outside the detected test globs, so only extra_protected covers the file.
    (worktree / "specs").mkdir()
    (worktree / "specs" / "locked.txt").write_text("locked\n")
    script(tmp_path, lane_env, body)
    settings = make_lane_settings(loop={"extra_protected": ["specs/locked.txt"]})
    go(tmp_path, settings, worktree, "true")
    assert (worktree / "specs" / "locked.txt").read_text() == "locked\n"
    assert (worktree / "src" / "new.py").exists()


@pytest.mark.parametrize("protected", [["tests/test_a.py"], ["tests/**"]])
def test_copy_out_refuses_the_deletion_of_a_protected_file(make_cfg, fake, worktree, protected):
    from subagent.vm import AppleContainerBackend

    backend = AppleContainerBackend(make_cfg())
    vm = new_slot(backend, worktree)
    backend.copy_in(vm)
    (fake.volume_dir(vm.volume) / "tests" / "test_a.py").unlink()
    (fake.volume_dir(vm.volume) / "README.md").unlink()
    report = backend.copy_out(vm, allowed_write_paths=["**"], protected=protected)
    assert (worktree / "tests" / "test_a.py").exists()
    assert "tests/test_a.py" in report.refused
    assert "tests/test_a.py" not in report.applied
    assert not (worktree / "README.md").exists()  # an unprotected deletion still lands
    backend.destroy(vm)


def test_copy_out_refuses_the_deletion_of_a_whole_protected_directory(make_cfg, fake, worktree):
    import shutil

    from subagent.vm import AppleContainerBackend

    backend = AppleContainerBackend(make_cfg())
    vm = new_slot(backend, worktree)
    backend.copy_in(vm)
    shutil.move(str(fake.volume_dir(vm.volume) / "tests"), str(tmp_aside(worktree)))
    backend.copy_out(vm, allowed_write_paths=["**"], protected=["tests/**"])
    assert (worktree / "tests" / "test_a.py").exists()
    backend.destroy(vm)


def tmp_aside(worktree):
    return worktree.parent / "aside-tests"


def test_vm_trace_marks_nothing_protected_as_applied(
    make_lane_settings, lane_env, tmp_path, worktree
):
    (worktree / "specs").mkdir()
    (worktree / "specs" / "locked.txt").write_text("locked\n")
    script(tmp_path, lane_env, "rm specs/locked.txt\n")
    go(tmp_path, make_lane_settings(loop={"extra_protected": ["specs/locked.txt"]}),
       worktree, "true")
    copies = [r for r in read_trace(tmp_path / "trace.jsonl")
              if r["kind"] == "vm" and r["op"] == "copy_out"]
    assert copies and copies[-1]["outcome"] == "ok"
    assert (worktree / "specs" / "locked.txt").exists()
