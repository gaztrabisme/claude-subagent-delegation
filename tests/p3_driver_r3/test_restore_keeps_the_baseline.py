"""restore_protected must not cost the host any file (REVIEW-P3-claude-r2 BLOCKING 1).

Real /usr/bin/tar, the production form, over the volume directory.
"""

from __future__ import annotations

import os

import pytest

from subagent.vm import AppleContainerBackend
from tests.conftest import git_add_all
from tests.p2_isolation.conftest import new_slot

from .conftest import BIG, needs_real_tar, snapshot

PROTECTED = ["tests/test_a.py"]


@pytest.fixture
def big(worktree):
    with open(worktree / "data.bin", "wb") as handle:
        handle.write(b"\x07" * BIG)
    git_add_all(worktree)
    return worktree / "data.bin"


@pytest.fixture
def slot(make_cfg, fake, worktree, big):
    fake.scenario(tar_style="real")
    backend = AppleContainerBackend(make_cfg())
    vm = new_slot(backend, worktree)
    backend.copy_in(vm)
    assert "data.bin" in vm.baseline, "precondition: the large file is in the baseline"
    return backend, vm, fake.volume_dir(vm.volume)


def cycle(backend, vm):
    """What a verified container run does to the volume, then copy_out."""
    backend.restore_protected(vm, PROTECTED)
    return backend.copy_out(vm, allowed_write_paths=["**"], protected=PROTECTED)


@needs_real_tar
def test_an_unchanged_baseline_survives_restore_and_copy_out(slot, worktree):
    backend, vm, _ = slot
    before = snapshot(worktree)
    report = cycle(backend, vm)
    assert report.refused == {}, report.refused
    assert report.applied == []
    assert snapshot(worktree) == before
    assert (worktree / "data.bin").stat().st_size == BIG
    backend.destroy(vm)


def _symlink(vol):
    (vol / "src" / "a.py").unlink()
    os.symlink("/etc/passwd", vol / "src" / "a.py")


def _hardlink(vol):
    (vol / "src" / "b.py").unlink()
    os.link(vol / "src" / "a.py", vol / "src" / "b.py")


def _fifo(vol):
    (vol / "src" / "a.py").unlink()
    os.mkfifo(vol / "src" / "a.py")


def _oversize(vol):
    with open(vol / "src" / "a.py", "wb") as handle:
        handle.truncate(BIG)


@needs_real_tar
@pytest.mark.parametrize(
    "mutate, path",
    [(_symlink, "src/a.py"), (_hardlink, "src/b.py"), (_fifo, "src/a.py"),
     (_oversize, "src/a.py")],
    ids=["symlink", "hardlink", "special-file", "oversized"],
)
def test_a_baseline_file_replaced_by_a_non_regular_one_is_refused_and_kept(
    slot, worktree, mutate, path
):
    backend, vm, vol = slot
    original = (worktree / path).read_bytes()
    mutate(vol)
    report = cycle(backend, vm)
    assert path in report.refused, report
    assert (worktree / path).read_bytes() == original
    assert not (worktree / path).is_symlink()
    assert (worktree / "data.bin").stat().st_size == BIG
    backend.destroy(vm)


@needs_real_tar
def test_legitimate_edits_still_apply_after_restore(slot, worktree):
    backend, vm, vol = slot
    (vol / "src" / "a.py").write_text("print('edited')\n")
    (vol / "src" / "b.py").unlink()
    (vol / "src" / "new.py").write_text("print('new')\n")
    (vol / "tests" / "test_a.py").write_text("def test_a():\n    pass\n")
    locked = (worktree / "tests" / "test_a.py").read_text()
    report = cycle(backend, vm)
    assert (worktree / "src" / "a.py").read_text() == "print('edited')\n"
    assert not (worktree / "src" / "b.py").exists()
    assert (worktree / "src" / "new.py").read_text() == "print('new')\n"
    assert (worktree / "tests" / "test_a.py").read_text() == locked
    assert (worktree / "data.bin").stat().st_size == BIG
    assert {"src/a.py", "src/b.py", "src/new.py"} <= set(report.applied)
    backend.destroy(vm)


@needs_real_tar
def test_the_volume_keeps_unprotected_files_the_copy_out_cannot_take(slot):
    """Restore leaves the worker's other files exactly as they were, large ones included."""
    backend, vm, vol = slot
    _symlink(vol)
    backend.restore_protected(vm, PROTECTED)
    assert (vol / "data.bin").stat().st_size == BIG
    assert (vol / "src" / "a.py").is_symlink()
    assert (vol / "tests" / "test_a.py").read_text() == "def test_a():\n    assert True\n"
    backend.destroy(vm)
