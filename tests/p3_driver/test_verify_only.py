"""Owner-selected acceptance checks join the volume only after the worker exits."""

import pytest

from subagent.runs import COMPLETED, FAILED
from subagent.vm import AppleContainerBackend, IsolationError, VmConfig, VmConfigError
from tests.p2_isolation.conftest import new_slot

from .test_container_run import go

CHECK = "tests/test_a.py"


@pytest.mark.parametrize("paths", [
    "one", [0], [""], ["/absolute"], ["../outside"], ["x/../test"], ["./test"],
    ["tests/"], ["a//b"], ["tests/*.py"], ["x?"], ["[ab]"], [".git/id"],
    [".subagent/log"], ["a\x00b"], ["a\nb"], ["C:\\foo"], ["~/test"],
])
def test_verify_only_needs_exact_safe_relative_files(paths):
    with pytest.raises(VmConfigError, match="verify_only"):
        VmConfig.from_table({"verify_only": paths})


def test_worker_cannot_see_or_replace_verifier_input(
    tmp_path, make_lane_settings, lane_env, worktree
):
    script = tmp_path / "write.sh"
    script.write_text(
        f"if ! test -e {CHECK}; then echo absent > seen.txt; fi\n"
        f"mkdir -p tests; echo fake > {CHECK}\n"
    )
    lane_env.scenario(claude_script=str(script))
    before = (worktree / CHECK).read_bytes()
    settings = make_lane_settings(vm={"verify_only": [CHECK]})
    run, _ = go(tmp_path, settings, worktree, f"grep -q 'assert True' {CHECK}")
    assert run.state == COMPLETED, run.error
    assert (worktree / "seen.txt").read_text() == "absent\n"
    assert (worktree / CHECK).read_bytes() == before


@pytest.mark.parametrize("mode", ["missing", "symlink", "untracked"])
def test_invalid_check_never_reaches_worker(
    mode, tmp_path, make_lane_settings, lane_env, worktree
):
    path = worktree / CHECK
    path.unlink()
    if mode == "symlink":
        path.symlink_to("../src/a.py")
    if mode == "untracked":
        path = worktree / "other.py"
        path.write_text("new")
    settings = make_lane_settings(vm={
        "verify_only": [path.relative_to(worktree).as_posix()], "copy_in_allow": ["**"],
    })
    run, _ = go(tmp_path, settings, worktree)
    assert run.state == FAILED
    assert "protected_unrestorable" in run.error
    assert not lane_env.worker_runs()


@pytest.mark.parametrize("mode", ["missing", "changed", "symlink", "symlinked_parent"])
def test_verify_only_must_still_match_original_at_restore(make_cfg, fake, worktree, mode):
    backend = AppleContainerBackend(make_cfg(verify_only=[CHECK]))
    vm = new_slot(backend, worktree)
    try:
        backend.copy_in(vm)
        path = worktree / CHECK
        if mode == "symlinked_parent":
            path.parent.rename(worktree / "moved")
            path.parent.symlink_to("moved")
        else:
            path.unlink()
        if mode == "changed":
            path.write_text("edited")
        if mode == "symlink":
            path.symlink_to("../src/a.py")
        with pytest.raises(IsolationError, match="protected_unrestorable"):
            backend.restore_protected(vm, [])
    finally:
        backend.destroy(vm)


def test_private_check_is_neither_a_deletion_nor_writable(make_cfg, fake, worktree):
    backend = AppleContainerBackend(make_cfg(verify_only=[CHECK]))
    vm = new_slot(backend, worktree)
    try:
        original = (worktree / CHECK).read_bytes()
        backend.copy_in(vm)
        path = fake.volume_dir(vm.volume) / CHECK
        assert not path.exists()
        assert backend.workspace_changed_files(vm) == 0
        path.parent.mkdir(exist_ok=True)
        path.write_text("worker edit")
        backend.restore_protected(vm, [])
        assert path.read_bytes() == original
        path.write_text("verifier edit")
        report = backend.copy_out(vm, allowed_write_paths=["**"])
        assert CHECK in report.refused
        assert (worktree / CHECK).read_bytes() == original
    finally:
        backend.destroy(vm)
