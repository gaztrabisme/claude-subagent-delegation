"""Members that fold to the same name on a case-insensitive, normalising host are refused
as a group before anything is written, and never overwrite or remove a host file."""

from __future__ import annotations

import os

import pytest

from tests.conftest import git_add_all

from .conftest import assert_normalised, new_slot

A = "print('a')\n"


@pytest.fixture
def vm(backend, worktree):
    vm = new_slot(backend, worktree)
    backend.copy_in(vm)
    return vm


def src_names(worktree):
    return sorted(os.listdir(worktree / "src"))


def run(backend, vm, fake, members, allowed=("src/**",), omit=()):
    fake.scenario(tar_style="dot", evil_members=members, omit_members=list(omit))
    return backend.copy_out(vm, allowed_write_paths=list(allowed))


def test_a_case_twin_of_a_baseline_file_refuses_the_whole_group(backend, vm, fake, worktree):
    report = run(backend, vm, fake, [{"name": "./src/A.py", "data": "unwanted\n"}])
    assert {"src/a.py", "src/A.py"} <= set(report.refused)
    assert all("collid" in report.refused[k].lower() or "case" in report.refused[k].lower()
               or "fold" in report.refused[k].lower() for k in ("src/a.py", "src/A.py"))
    assert (worktree / "src" / "a.py").read_text() == A
    assert src_names(worktree) == ["a.py", "b.py"]
    assert_normalised(report.refused)


def test_the_collision_does_not_stop_other_changes(backend, vm, fake, worktree):
    (fake.volume_dir(vm.volume) / "src" / "b.py").write_text("print('b edited')\n")
    report = run(backend, vm, fake, [{"name": "./src/A.py", "data": "unwanted\n"}])
    assert (worktree / "src" / "b.py").read_text() == "print('b edited')\n"
    assert "src/b.py" in report.applied


def test_the_twin_cannot_slip_past_a_narrow_allowlist_onto_the_allowed_name(
        backend, vm, fake, worktree):
    report = run(backend, vm, fake, [{"name": "./src/A.py", "data": "unwanted\n"}],
                 allowed=("src/a.py",))
    assert (worktree / "src" / "a.py").read_text() == A
    assert "src/A.py" in report.refused
    assert src_names(worktree) == ["a.py", "b.py"]


def test_a_read_only_baseline_file_and_its_twin_never_cause_a_host_delete(
        backend, vm, fake, worktree):
    os.chmod(fake.volume_dir(vm.volume) / "src" / "a.py", 0o444)
    report = run(backend, vm, fake, [{"name": "./src/A.py", "data": "unwanted\n"}])
    assert (worktree / "src" / "a.py").read_text() == A
    assert {"src/a.py", "src/A.py"} <= set(report.refused)


def test_deleting_a_file_and_adding_a_case_twin_symlink_does_not_delete_the_host_file(
        backend, vm, fake, worktree):
    report = run(backend, vm, fake,
                 [{"name": "./src/A.py", "type": "symlink", "linkname": "/etc/passwd"}],
                 omit=["src/a.py"])
    assert (worktree / "src" / "a.py").read_text() == A
    assert "src/A.py" in report.refused
    assert src_names(worktree) == ["a.py", "b.py"]


def test_three_way_groups_are_refused_in_full(backend, vm, fake, worktree):
    report = run(backend, vm, fake, [{"name": "./src/A.py", "data": "1"},
                                     {"name": "./src/a.PY", "data": "2"}])
    assert {"src/a.py", "src/A.py", "src/a.PY"} <= set(report.refused)
    assert (worktree / "src" / "a.py").read_text() == A


def test_unicode_normalisation_twins_are_refused_and_nothing_is_written(
        backend, vm, fake, worktree):
    composed, decomposed = "src/é.py", "src/é.py"
    report = run(backend, vm, fake, [{"name": "./" + composed, "data": "1"},
                                     {"name": "./" + decomposed, "data": "2"}])
    assert {composed, decomposed} <= set(report.refused)
    assert src_names(worktree) == ["a.py", "b.py"]


def test_twin_members_that_are_new_are_both_refused_and_neither_is_written(
        backend, vm, fake, worktree):
    report = run(backend, vm, fake, [{"name": "./src/New.py", "data": "1"},
                                     {"name": "./src/new.py", "data": "2"}])
    assert {"src/New.py", "src/new.py"} <= set(report.refused)
    assert src_names(worktree) == ["a.py", "b.py"]


def test_colliding_directories_are_keyed_without_a_slash_and_protect_their_children(
        backend, worktree, fake):
    (worktree / "lib" / "pkg").mkdir(parents=True)
    (worktree / "lib" / "pkg" / "mod.py").write_text("x = 1\n")
    git_add_all(worktree)
    vm = new_slot(backend, worktree)
    backend.copy_in(vm)
    report = run(backend, vm, fake, [{"name": "./lib/Pkg/", "type": "dir"}],
                 allowed=("lib/**", "src/**"))
    assert {"lib/pkg", "lib/Pkg"} <= set(report.refused)
    assert_normalised(report.refused)
    assert (worktree / "lib" / "pkg" / "mod.py").read_text() == "x = 1\n"


def test_distinct_names_are_not_mistaken_for_a_collision(backend, vm, fake, worktree):
    (fake.volume_dir(vm.volume) / "src" / "c.py").write_text("c\n")
    (fake.volume_dir(vm.volume) / "src" / "d.py").write_text("d\n")
    report = run(backend, vm, fake, [])
    assert report.refused == {}
    assert (worktree / "src" / "c.py").exists() and (worktree / "src" / "d.py").exists()
