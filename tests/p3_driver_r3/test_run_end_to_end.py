"""A whole container run through Registry, real tar (CONTRACT r3 items 1 to 4)."""

from __future__ import annotations

import pytest

from subagent.runs import COMPLETED, FAILED, Registry
from subagent.telemetry.trace import Trace
from tests.p3_driver.conftest import LANE, wait

from .conftest import BIG, needs_real_tar, snapshot

EMPTY = {"networks": [], "volumes": [], "containers": []}


def go(tmp_path, settings, worktree, verification="true"):
    reg = Registry(settings, start_reaper=False, trace=Trace(tmp_path / "trace.jsonl"))
    try:
        agent = reg.create_agent("p3", worktree, provider=LANE)
        return wait(agent.delegate("do it", verification))
    finally:
        reg.shutdown()


def script(tmp_path, lane_env, body):
    path = tmp_path / "worker.sh"
    path.write_text("mkdir -p src\necho 'VALUE = 42' > src/new.py\n" + body)
    lane_env.scenario(claude_script=str(path), tar_style="real")


@pytest.fixture
def big(worktree):
    (worktree / "data.bin").write_bytes(b"\x07" * BIG)


PROTECT = {"extra_protected": ["tests/test_a.py"]}


@needs_real_tar
def test_a_verified_run_leaves_every_unchanged_baseline_file_intact(
    make_lane_settings, lane_env, tmp_path, worktree, big
):
    before = snapshot(worktree)
    run = go(tmp_path, make_lane_settings(loop=PROTECT), worktree, "test -f src/new.py")
    assert run.state == COMPLETED, (run.state, run.error)
    after = snapshot(worktree)
    for rel, content in before.items():
        assert after.get(rel) == content, rel
    assert (worktree / "data.bin").stat().st_size == BIG
    assert (worktree / "src" / "new.py").exists()


@needs_real_tar
@pytest.mark.parametrize(
    "body, path",
    [
        ("rm src/a.py\nln -s /etc/hostname src/a.py\n", "src/a.py"),
        ("rm src/b.py\nln src/a.py src/b.py\n", "src/b.py"),
    ],
    ids=["symlink", "hardlink"],
)
def test_a_baseline_file_swapped_for_a_link_by_the_worker_stays_on_the_host(
    make_lane_settings, lane_env, tmp_path, worktree, big, body, path
):
    original = (worktree / path).read_bytes()
    script(tmp_path, lane_env, body)
    go(tmp_path, make_lane_settings(loop=PROTECT), worktree, "true")
    assert (worktree / path).read_bytes() == original
    assert not (worktree / path).is_symlink()
    assert (worktree / "data.bin").stat().st_size == BIG
    assert lane_env.resources() == EMPTY


@needs_real_tar
def test_legitimate_worker_edits_still_apply_in_a_verified_run(
    make_lane_settings, lane_env, tmp_path, worktree, big
):
    script(tmp_path, lane_env, "echo 'print(1)' > src/a.py\nrm src/b.py\n")
    run = go(tmp_path, make_lane_settings(loop=PROTECT), worktree, "grep -q 'print(1)' src/a.py")
    assert run.state == COMPLETED, (run.state, run.error)
    assert (worktree / "src" / "a.py").read_text() == "print(1)\n"
    assert not (worktree / "src" / "b.py").exists()
    assert (worktree / "data.bin").stat().st_size == BIG


@needs_real_tar
@pytest.mark.parametrize("how", ["symlink", "directory"])
def test_a_protected_file_that_cannot_be_restored_fails_the_run_closed(
    make_lane_settings, lane_env, tmp_path, worktree, how
):
    """The host's locked file stops being a regular file after copy_in; never verify without it."""
    host = worktree / "tests" / "test_a.py"
    if how == "symlink":
        swap = f"rm {host}\nln -s {worktree / 'README.md'} {host}\n"
    else:
        swap = f"rm {host}\nmkdir {host}\n"
    script(tmp_path, lane_env, swap)
    run = go(tmp_path, make_lane_settings(loop=PROTECT), worktree, "true")
    assert run.state == FAILED, (run.state, run.error)
    assert "protected_unrestorable" in str(run.error), run.error
    assert lane_env.named_runs("subagent-verify-") == []
    assert not (worktree / "src" / "new.py").exists()
    assert lane_env.resources() == EMPTY


@needs_real_tar
def test_a_protected_file_the_host_deleted_since_copy_in_is_not_an_error(
    make_lane_settings, lane_env, tmp_path, worktree
):
    host = worktree / "tests" / "test_a.py"
    script(tmp_path, lane_env, f"rm {host}\n")
    run = go(tmp_path, make_lane_settings(loop=PROTECT), worktree, "true")
    assert run.state == COMPLETED, (run.state, run.error)


@needs_real_tar
def test_restore_failure_is_named_at_backend_level(make_cfg, fake, worktree):
    from subagent.vm import AppleContainerBackend, IsolationError
    from tests.p2_isolation.conftest import new_slot

    fake.scenario(tar_style="real")
    backend = AppleContainerBackend(make_cfg())
    vm = new_slot(backend, worktree)
    backend.copy_in(vm)
    host = worktree / "tests" / "test_a.py"
    host.unlink()
    host.symlink_to(worktree / "README.md")
    with pytest.raises(IsolationError) as caught:
        backend.restore_protected(vm, ["tests/test_a.py"])
    assert caught.value.reason == "protected_unrestorable"
    backend.destroy(vm)
