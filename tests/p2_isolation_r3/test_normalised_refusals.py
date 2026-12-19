"""Refusal keys match staging's baseline keys for the archives real tar produces."""

from __future__ import annotations

import os

import pytest

from subagent import staging
from subagent.vm import IsolationError
from tests.conftest import git_add_all

from .conftest import assert_normalised, needs_real_tar, new_slot, snapshot

STYLES = ["bare", "dot", pytest.param("real", marks=needs_real_tar)]
FS_KINDS = ["symlink", "fifo", "oversized"]


@pytest.fixture
def vm(backend, worktree):
    vm = new_slot(backend, worktree)
    backend.copy_in(vm)
    return vm


def replace_a_py(vol, kind):
    target = vol / "src" / "a.py"
    target.unlink()
    if kind == "symlink":
        os.symlink("/etc/passwd", target)
    elif kind == "fifo":
        os.mkfifo(target)
    else:
        with open(target, "wb") as handle:
            handle.truncate(staging.DEFAULT_MAX_FILE_BYTES + 1)


@pytest.mark.parametrize("style", STYLES)
def test_an_unchanged_volume_refuses_nothing_and_changes_nothing(
        backend, vm, fake, worktree, style):
    fake.scenario(tar_style=style)
    before = snapshot(worktree)
    report = backend.copy_out(vm, allowed_write_paths=["**"])
    assert report.refused == {}, report.refused
    assert report.applied == []
    assert snapshot(worktree) == before


@needs_real_tar
def test_a_clean_run_with_real_tar_applies_the_edits_and_refuses_nothing(
        backend, vm, fake, worktree):
    fake.scenario(tar_style="real")
    vol = fake.volume_dir(vm.volume)
    (vol / "src" / "a.py").write_text("print('edited')\n")
    (vol / "src" / "b.py").unlink()
    (vol / "src" / "new.py").write_text("print('new')\n")
    (vol / "src" / "pkg").mkdir()
    (vol / "src" / "pkg" / "m.py").write_text("m = 1\n")
    report = backend.copy_out(vm, allowed_write_paths=["src/**"])
    assert report.refused == {}, report.refused
    assert (worktree / "src" / "a.py").read_text() == "print('edited')\n"
    assert not (worktree / "src" / "b.py").exists()
    assert (worktree / "src" / "new.py").read_text() == "print('new')\n"
    assert (worktree / "src" / "pkg" / "m.py").read_text() == "m = 1\n"
    assert (worktree / "tests" / "test_a.py").read_text() == "def test_a():\n    assert True\n"


@pytest.mark.parametrize("kind", FS_KINDS)
@pytest.mark.parametrize("style", STYLES)
def test_a_baseline_file_replaced_by_a_special_file_survives_and_is_keyed_normalised(
        backend, vm, fake, worktree, style, kind):
    fake.scenario(tar_style=style)
    vol = fake.volume_dir(vm.volume)
    replace_a_py(vol, kind)
    (vol / "src" / "b.py").write_text("print('b edited')\n")
    report = backend.copy_out(vm, allowed_write_paths=["src/**"])
    assert (worktree / "src" / "a.py").read_text() == "print('a')\n"
    assert not (worktree / "src" / "a.py").is_symlink()
    assert report.refused.get("src/a.py"), report.refused
    assert_normalised(report.refused)
    assert (worktree / "src" / "b.py").read_text() == "print('b edited')\n"


@pytest.mark.parametrize("style", ["dot", pytest.param("real", marks=needs_real_tar)])
def test_a_baseline_file_replaced_by_a_hard_link_survives(backend, vm, fake, worktree, style):
    fake.scenario(tar_style=style)
    vol = fake.volume_dir(vm.volume)
    (vol / "src" / "a.py").unlink()
    os.link(vol / "src" / "b.py", vol / "src" / "a.py")
    before = {n: (worktree / "src" / n).read_text() for n in ("a.py", "b.py")}
    report = backend.copy_out(vm, allowed_write_paths=["src/**"])
    # tar stores the second name of a linked pair as a hard link; which one that is depends on
    # directory order, so check the invariant: the refused one is untouched on the host
    refused = {k for k in report.refused if k in ("src/a.py", "src/b.py")}
    assert len(refused) == 1, report.refused
    assert_normalised(report.refused)
    for key in refused:
        name = key.split("/")[1]
        assert (worktree / key).read_text() == before[name]
    assert (worktree / "src" / "a.py").exists() and (worktree / "src" / "b.py").exists()


def test_a_baseline_file_replaced_by_a_device_survives_with_dot_names(
        backend, vm, fake, worktree):
    fake.scenario(tar_style="dot", omit_members=["src/a.py"],
                  evil_members=[{"name": "./src/a.py", "type": "chr"}])
    report = backend.copy_out(vm, allowed_write_paths=["src/**"])
    assert (worktree / "src" / "a.py").read_text() == "print('a')\n"
    assert report.refused.get("src/a.py")
    assert_normalised(report.refused)


def test_a_hard_link_member_with_dot_names_is_refused_under_its_normalised_name(
        backend, vm, fake, worktree):
    fake.scenario(tar_style="dot", omit_members=["src/a.py"],
                  evil_members=[{"name": "./src/a.py", "type": "hardlink",
                                 "linkname": "./src/b.py"}])
    report = backend.copy_out(vm, allowed_write_paths=["src/**"])
    assert (worktree / "src" / "a.py").read_text() == "print('a')\n"
    assert report.refused.get("src/a.py")
    assert_normalised(report.refused)


def test_the_root_entry_and_dot_prefix_are_never_refused_or_keyed(backend, vm, fake):
    fake.scenario(tar_style="dot", evil_members=[{"name": "./src/pipe", "type": "fifo"}])
    report = backend.copy_out(vm, allowed_write_paths=["src/**"])
    assert set(report.refused) == {"src/pipe"}


def test_names_that_cannot_be_normalised_keep_their_raw_form_and_match_no_baseline(
        backend, vm, fake, worktree, tmp_path):
    fake.scenario(tar_style="dot", evil_members=[{"name": "./../escape.txt", "data": "p"},
                                                 {"name": "/abs.txt", "data": "p"}])
    before = snapshot(worktree)
    report = backend.copy_out(vm, allowed_write_paths=["**"])
    assert any(k.endswith("escape.txt") for k in report.refused)
    assert "/abs.txt" in report.refused
    assert snapshot(worktree) == before
    assert not list(tmp_path.rglob("escape.txt"))


@pytest.mark.parametrize("style", STYLES)
def test_a_baseline_file_over_the_size_threshold_survives_an_unchanged_copy_out(
        backend, worktree, fake, style):
    big = worktree / "src" / "data.bin"
    big.write_bytes(b"\0" * (staging.DEFAULT_MAX_FILE_BYTES + 1024))
    vm = new_slot(backend, worktree)
    backend.copy_in(vm)
    fake.scenario(tar_style=style)
    report = backend.copy_out(vm, allowed_write_paths=["**"])
    assert big.exists() and big.stat().st_size == staging.DEFAULT_MAX_FILE_BYTES + 1024
    assert_normalised(report.refused)
    assert "src/a.py" not in report.refused


@pytest.mark.parametrize("style", STYLES)
def test_a_baseline_file_over_the_total_cap_survives_the_abort(
        make_backend, worktree, fake, style):
    big = worktree / "src" / "data.bin"
    big.write_bytes(b"\0" * (2 << 20))
    git_add_all(worktree)
    b = make_backend(copy_out_max_bytes=1 << 20)
    vm = new_slot(b, worktree)
    b.copy_in(vm)
    fake.scenario(tar_style=style)
    with pytest.raises(IsolationError) as err:
        b.copy_out(vm, allowed_write_paths=["**"])
    assert err.value.reason == "copy_out_too_large"
    assert big.stat().st_size == 2 << 20
