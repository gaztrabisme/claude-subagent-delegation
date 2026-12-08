"""CI-1 r2b: every chown the root helper runs is exactly `chown -h -R <user> /workspace`.
See SPEC.md."""

from __future__ import annotations

import pytest

from .conftest import new_slot

EXACT = ["chown", "-h", "-R", "1000:1000", "/workspace"]


def _chown_execs(fake) -> list[dict]:
    return [c for c in fake.subs("exec") if c["command"] and c["command"][0] == "chown"]


@pytest.fixture
def vm(backend, worktree):
    return new_slot(backend, worktree)


def test_copy_in_runs_exactly_one_chown_with_the_exact_argv(backend, vm, fake):
    backend.copy_in(vm)
    chowns = _chown_execs(fake)
    assert [c["command"] for c in chowns] == [EXACT]


def test_restore_protected_runs_exactly_one_chown_with_the_exact_argv(backend, vm, fake):
    backend.copy_in(vm)
    before = len(_chown_execs(fake))
    (fake.volume_dir(vm.volume) / "tests" / "test_a.py").write_text("broken\n")
    backend.restore_protected(vm, ["tests/**"])
    chowns = _chown_execs(fake)[before:]
    assert [c["command"] for c in chowns] == [EXACT]


def test_the_owner_operand_is_the_configured_worker_user(fake, make_backend, worktree):
    backend = make_backend(user="1234:1234")
    vm = new_slot(backend, worktree)
    backend.copy_in(vm)
    (fake.volume_dir(vm.volume) / "tests" / "test_a.py").write_text("broken\n")
    backend.restore_protected(vm, ["tests/**"])
    assert [c["command"] for c in _chown_execs(fake)] == [
        ["chown", "-h", "-R", "1234:1234", "/workspace"]] * 2
