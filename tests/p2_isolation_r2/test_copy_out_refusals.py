"""copy_out lists every refused member by name and never turns one into a host delete."""

from __future__ import annotations

import os

import pytest

from .conftest import new_slot

KINDS = {
    "symlink": {"type": "symlink", "linkname": "/etc/passwd"},
    "hardlink": {"type": "hardlink", "linkname": "src/b.py"},
    "device": {"type": "chr"},
    "fifo": {"type": "fifo"},
}


@pytest.fixture
def vm(backend, worktree):
    vm = new_slot(backend, worktree)
    backend.copy_in(vm)
    return vm


def snapshot(root):
    return {str(p.relative_to(root)): (p.read_text() if p.is_file() else None)
            for p in sorted(root.rglob("*"))}


@pytest.mark.parametrize("kind", sorted(KINDS))
def test_a_baseline_file_replaced_by_a_special_member_survives_and_is_listed(
        backend, vm, fake, worktree, kind):
    vol = fake.volume_dir(vm.volume)
    (vol / "src" / "b.py").write_text("print('b changed')\n")
    fake.scenario(omit_members=["src/a.py"], evil_members=[{"name": "src/a.py", **KINDS[kind]}])
    report = backend.copy_out(vm, allowed_write_paths=["src/**"])
    assert (worktree / "src" / "a.py").read_text() == "print('a')\n"
    assert not (worktree / "src" / "a.py").is_symlink()
    assert report.refused.get("src/a.py"), report.refused
    assert "src/a.py" not in report.applied
    assert (worktree / "src" / "b.py").read_text() == "print('b changed')\n"
    assert "src/b.py" in report.applied


@pytest.mark.parametrize("kind", sorted(KINDS))
def test_a_new_special_member_is_listed_and_never_created(backend, vm, fake, worktree, kind):
    fake.scenario(evil_members=[{"name": "src/new_x", **KINDS[kind]}])
    before = snapshot(worktree)
    report = backend.copy_out(vm, allowed_write_paths=["src/**"])
    assert report.refused.get("src/new_x")
    assert snapshot(worktree) == before
    assert not any(p.is_symlink() for p in worktree.rglob("*"))


def test_a_baseline_file_outside_the_allowed_paths_replaced_by_a_symlink_survives(
        backend, vm, fake, worktree):
    fake.scenario(omit_members=["tests/test_a.py"],
                  evil_members=[{"name": "tests/test_a.py", **KINDS["symlink"]}])
    report = backend.copy_out(vm, allowed_write_paths=["src/**"])
    assert (worktree / "tests" / "test_a.py").read_text() == "def test_a():\n    assert True\n"
    assert "tests/test_a.py" in report.refused


def test_a_member_whose_host_write_fails_is_listed_by_name(backend, vm, fake, worktree):
    long_name = "src/" + "x" * 300
    fake.scenario(evil_members=[{"name": long_name, "data": "y"}])
    report = backend.copy_out(vm, allowed_write_paths=["src/**"])
    assert report.refused.get(long_name)
    assert long_name not in report.applied
    assert (worktree / "src" / "a.py").read_text() == "print('a')\n"


def test_unsafe_names_are_listed_as_given(backend, vm, fake, worktree, tmp_path):
    absolute = str(tmp_path / "escape.txt")
    fake.scenario(evil_members=[{"name": "../escape.txt", "data": "p"},
                                {"name": absolute, "data": "p"},
                                {"name": "src/../../escape2.txt", "data": "p"}])
    report = backend.copy_out(vm, allowed_write_paths=["**"])
    for name in ("../escape.txt", absolute, "src/../../escape2.txt"):
        assert report.refused.get(name), (name, report.refused)
    assert not list(tmp_path.rglob("escape*.txt"))


def test_everything_refused_is_listed_together_with_a_reason_string(backend, vm, fake):
    members = [{"name": f"src/bad_{kind}", **spec} for kind, spec in KINDS.items()]
    members.append({"name": "../up.txt", "data": "p"})
    fake.scenario(evil_members=members)
    report = backend.copy_out(vm, allowed_write_paths=["src/**"])
    wanted = {f"src/bad_{k}" for k in KINDS} | {"../up.txt"}
    assert wanted <= set(report.refused)
    assert all(isinstance(r, str) and r for r in report.refused.values())


def test_refusals_do_not_cancel_legitimate_changes(backend, vm, fake, worktree):
    vol = fake.volume_dir(vm.volume)
    (vol / "src" / "a.py").write_text("print('changed')\n")
    os.symlink("/etc/passwd", vol / "src" / "evil_link")
    report = backend.copy_out(vm, allowed_write_paths=["src/**"])
    assert (worktree / "src" / "a.py").read_text() == "print('changed')\n"
    assert report.applied == ["src/a.py"] or "src/a.py" in report.applied
    assert "src/evil_link" in report.refused
