"""copy_out writes only into registered package worktrees (CONTRACT section 4)."""

from __future__ import annotations

import os

import pytest

from subagent.telemetry.trace import Trace
from subagent.vm import AppleContainerBackend, IsolationError
from tests.p2_isolation.conftest import new_slot

from .conftest import LANE, read_trace, wait


@pytest.fixture
def build(fake, make_cfg, tmp_path):
    def make(registry, trace=None):
        return AppleContainerBackend(make_cfg(), trace=trace, worktrees=registry)

    return make


def _put(fake, vm, rel, text):
    target = fake.volume_dir(vm.volume) / rel
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(text)


def test_registered_worktree_receives_the_copy_out(build, fake, worktree):
    from subagent.vm import WorktreeRegistry

    registry = WorktreeRegistry()
    registry.register(worktree)
    backend = build(registry)
    vm = new_slot(backend, worktree)
    backend.copy_in(vm)
    _put(fake, vm, "src/new.py", "VALUE = 42\n")
    report = backend.copy_out(vm, allowed_write_paths=["src/**"])
    assert "src/new.py" in report.applied
    assert (worktree / "src" / "new.py").read_text() == "VALUE = 42\n"
    backend.destroy(vm)


def test_unregistered_worktree_is_refused_and_nothing_is_written(build, fake, worktree, tmp_path):
    from subagent.vm import WorktreeRegistry

    trace_path = tmp_path / "trace.jsonl"
    registry = WorktreeRegistry()
    registry.register(worktree)
    backend = build(registry, trace=Trace(trace_path))
    vm = new_slot(backend, worktree)
    backend.copy_in(vm)
    registry.unregister(worktree)
    _put(fake, vm, "src/new.py", "VALUE = 42\n")
    with pytest.raises(IsolationError) as caught:
        backend.copy_out(vm, allowed_write_paths=["src/**"])
    assert caught.value.reason == "worktree_not_registered"
    assert not (worktree / "src" / "new.py").exists()
    refused = [r for r in read_trace(trace_path)
               if r["kind"] == "vm" and r["op"] == "copy_out"]
    assert refused and refused[-1]["outcome"] == "refused"
    assert refused[-1]["reason"] == "worktree_not_registered"
    backend.destroy(vm)


def test_another_registered_path_does_not_authorise_this_one(build, fake, worktree, decoy):
    from subagent.vm import WorktreeRegistry

    registry = WorktreeRegistry()
    registry.register(worktree)
    backend = build(registry)
    vm = new_slot(backend, worktree)
    backend.copy_in(vm)
    registry.unregister(worktree)
    registry.register(decoy)
    with pytest.raises(IsolationError) as caught:
        backend.copy_out(vm, allowed_write_paths=["**"])
    assert caught.value.reason == "worktree_not_registered"
    assert (decoy / "keep.txt").read_text() == "untouched\n"
    backend.destroy(vm)


def test_a_symlink_alias_of_a_registered_worktree_is_the_same_worktree(
    build, fake, worktree, tmp_path
):
    from subagent.vm import WorktreeRegistry

    alias = tmp_path / "alias"
    os.symlink(worktree, alias)
    registry = WorktreeRegistry()
    registry.register(alias)
    assert worktree in registry
    assert alias in registry
    registry.unregister(worktree)
    assert alias not in registry


def test_a_backend_without_a_registry_keeps_the_p2_behaviour(make_cfg, fake, worktree):
    backend = AppleContainerBackend(make_cfg())
    vm = new_slot(backend, worktree)
    backend.copy_in(vm)
    _put(fake, vm, "src/new.py", "VALUE = 1\n")
    assert "src/new.py" in backend.copy_out(vm, allowed_write_paths=["src/**"]).applied
    backend.destroy(vm)


@pytest.mark.parametrize("kind", ["plain_dir", "git_directory", "workspace_root"])
def test_a_run_outside_a_registered_package_worktree_is_refused(
    make_lane_settings, lane_env, tmp_path, kind
):
    from subagent.runs import FAILED, Registry

    settings = make_lane_settings()
    if kind == "plain_dir":
        target = tmp_path / "plain"
        target.mkdir()
    elif kind == "git_directory":
        target = tmp_path / "main-checkout"
        (target / ".git").mkdir(parents=True)
    else:
        target = settings.workspace
        (target / ".git").write_text("gitdir: /nonexistent/main/.git/worktrees/x\n")
    (target / "src").mkdir(exist_ok=True)
    reg = Registry(settings, start_reaper=False)
    try:
        agent = reg.create_agent("p3", target, provider=LANE)
        run = wait(agent.delegate("do it", "true"))
    finally:
        reg.shutdown()
    assert run.state == FAILED
    reasons = ("worktree_not_registered", "worktree_is_main_checkout")
    assert any(r in str(run.error) for r in reasons), run.error
    assert lane_env.worker_runs() == []
    assert lane_env.resources() == {"networks": [], "volumes": [], "containers": []}
    assert not (target / "src" / "new.py").exists()
