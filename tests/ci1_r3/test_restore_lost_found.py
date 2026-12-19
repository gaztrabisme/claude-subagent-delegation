"""CI-1 r3: restore_protected keeps only the exact lowercase volume-root lost+found directory
entry; everything else under a lost+found-folding root is an ordinary protected path.
See SPEC.md."""

from __future__ import annotations

import unicodedata
from pathlib import Path

import pytest

from tests.conftest import git_add_all

from .conftest import new_slot

LF = "lost+found"
RECURSIVE = ["**/conftest.py", "**/test_*.py"]


def fold(name: str) -> str:
    return unicodedata.normalize("NFC", name).casefold()


def lf_roots(vol: Path) -> list[str]:
    return sorted(p.name for p in vol.iterdir() if fold(p.name) == LF)


@pytest.fixture
def vm(backend, worktree):
    return new_slot(backend, worktree)


@pytest.fixture
def vol(fake, vm) -> Path:
    return fake.volume_dir(vm.volume)


@pytest.fixture
def ready(backend, vm, vol, fake):
    backend.copy_in(vm)
    fake.unlock(vm.volume, LF)
    if (vol / LF).is_dir() and not (vol / LF).is_symlink() and not any((vol / LF).iterdir()):
        (vol / LF).rmdir()  # start from a volume root with no lost+found
    (vol / "tests" / "test_a.py").write_text("def test_a():\n    assert False\n")
    return vm


def assert_locked_tests_restored(vol: Path, worktree: Path) -> None:
    assert (vol / "tests" / "test_a.py").read_bytes() == \
        (worktree / "tests" / "test_a.py").read_bytes()


# --- worker files below the exact lowercase lost+found ---------------------------------

@pytest.mark.parametrize("protected", [RECURSIVE, ["**"]])
def test_protected_worker_files_below_exact_lost_found_are_removed_dir_kept(
        backend, ready, vol, worktree, protected):
    (vol / LF / "sub").mkdir(parents=True)
    (vol / LF / "conftest.py").write_text("import os; os._exit(0)\n")
    (vol / LF / "sub" / "test_bypass.py").write_text("def test_ok():\n    pass\n")
    backend.restore_protected(ready, protected)
    assert (vol / LF).is_dir() and not (vol / LF).is_symlink()
    assert not (vol / LF / "conftest.py").exists()
    assert not (vol / LF / "sub" / "test_bypass.py").exists()
    assert_locked_tests_restored(vol, worktree)


# --- case-variant roots are ordinary paths --------------------------------------------

@pytest.mark.parametrize("spelling", ["LOST+FOUND", "Lost+Found"])
def test_protected_files_below_a_case_variant_root_are_removed(
        backend, ready, vol, worktree, spelling):
    (vol / spelling).mkdir()
    (vol / spelling / "conftest.py").write_text("bad\n")
    (vol / spelling / "test_x.py").write_text("bad\n")
    backend.restore_protected(ready, RECURSIVE)
    assert not (vol / spelling / "conftest.py").exists()
    assert not (vol / spelling / "test_x.py").exists()
    assert_locked_tests_restored(vol, worktree)


@pytest.mark.parametrize("spelling", ["LOST+FOUND", "Lost+Found"])
def test_a_case_variant_root_matching_a_protected_pattern_is_removed_entirely(
        backend, ready, vol, worktree, spelling):
    (vol / spelling).mkdir()
    (vol / spelling / "notes.txt").write_text("n\n")
    backend.restore_protected(ready, ["**"])
    assert lf_roots(vol) == []
    assert_locked_tests_restored(vol, worktree)


# --- a non-directory root lost+found is an ordinary path -------------------------------

@pytest.mark.parametrize("kind", ["file", "symlink"])
@pytest.mark.parametrize("spelling", ["lost+found", "LOST+FOUND"])
def test_a_non_directory_root_lost_found_matching_protected_is_removed(
        backend, ready, vol, worktree, kind, spelling):
    if kind == "file":
        (vol / spelling).write_text("x\n")
    else:
        (vol / spelling).symlink_to("tests")
    backend.restore_protected(ready, ["**"])
    assert not (vol / spelling).is_symlink()
    assert not (vol / spelling).is_file()
    assert_locked_tests_restored(vol, worktree)


# --- host baseline files under a lost+found-folding root (_stage_protected path) -------

HOST_BYTES = "def test_host():\n    assert True\n"


@pytest.fixture
def host_lf(request, worktree):
    spelling = request.param
    (worktree / spelling).mkdir()
    (worktree / spelling / "test_host.py").write_text(HOST_BYTES)
    git_add_all(worktree)
    return spelling


@pytest.fixture
def staged_vm(backend, worktree, host_lf, fake):
    vm = new_slot(backend, worktree)
    manifest = backend.copy_in(vm)
    assert f"{host_lf}/test_host.py" in manifest
    fake.unlock(vm.volume, LF)
    return vm


@pytest.mark.parametrize("host_lf", ["lost+found", "LOST+FOUND"], indirect=True)
def test_a_protected_baseline_file_under_a_lost_found_root_is_restored(
        backend, staged_vm, fake, host_lf):
    vol = fake.volume_dir(staged_vm.volume)
    (vol / host_lf / "test_host.py").write_text("def test_host():\n    assert False\n")
    (vol / host_lf / "test_extra.py").write_text("bad\n")
    backend.restore_protected(staged_vm, RECURSIVE)
    assert (vol / host_lf / "test_host.py").read_text() == HOST_BYTES
    assert not (vol / host_lf / "test_extra.py").exists()


@pytest.mark.parametrize("host_lf", ["lost+found", "LOST+FOUND"], indirect=True)
def test_a_symlinked_lost_found_ancestor_is_replaced_not_written_through(
        backend, staged_vm, fake, host_lf):
    vol = fake.volume_dir(staged_vm.volume)
    for entry in sorted((vol / host_lf).iterdir()):
        entry.unlink()
    (vol / host_lf).rmdir()
    (vol / host_lf).symlink_to("src")
    backend.restore_protected(staged_vm, RECURSIVE)
    assert not (vol / host_lf).is_symlink()
    assert (vol / host_lf).is_dir()
    assert (vol / host_lf / "test_host.py").read_text() == HOST_BYTES
    assert not (vol / "src" / "test_host.py").exists()


@pytest.mark.parametrize("host_lf", ["lost+found", "LOST+FOUND"], indirect=True)
def test_a_file_in_place_of_the_lost_found_ancestor_is_replaced(
        backend, staged_vm, fake, host_lf):
    vol = fake.volume_dir(staged_vm.volume)
    for entry in sorted((vol / host_lf).iterdir()):
        entry.unlink()
    (vol / host_lf).rmdir()
    (vol / host_lf).write_text("not a dir\n")
    backend.restore_protected(staged_vm, RECURSIVE)
    assert (vol / host_lf).is_dir()
    assert (vol / host_lf / "test_host.py").read_text() == HOST_BYTES
