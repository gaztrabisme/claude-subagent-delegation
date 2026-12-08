"""CI-1: copy_in tolerates the root-owned lost+found of a fresh ext4 volume; lost+found never
reaches the package worktree; every other wipe failure still fails closed. See SPEC.md."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from subagent.vm import IsolationError

from .conftest import TAG, new_slot

LF = "lost+found"


def tree(root: Path) -> dict[str, bytes | str | None]:
    """Every path under root, minus the volume-root lost+found subtree: file bytes,
    'link:<target>' for a symlink, None for a directory."""
    out: dict[str, bytes | str | None] = {}
    for path in sorted(root.rglob("*")):
        rel = path.relative_to(root).as_posix()
        if rel == LF or rel.startswith(LF + "/"):
            continue
        if path.is_symlink():
            out[rel] = "link:" + os.readlink(path)
        elif path.is_dir():
            out[rel] = None
        else:
            out[rel] = path.read_bytes()
    return out


def files(root: Path) -> dict[str, bytes]:
    return {k: v for k, v in tree(root).items() if isinstance(v, bytes)}


def host_files(worktree: Path) -> dict[str, bytes]:
    return {k: v for k, v in files(worktree).items() if k != ".git"}


@pytest.fixture
def vm(backend, worktree):
    return new_slot(backend, worktree)


@pytest.fixture
def vol(fake, vm) -> Path:
    return fake.volume_dir(vm.volume)


def under_lf(rel: str) -> bool:
    return rel == LF or rel.startswith(LF + "/")


# --- the fake models the live volume (these pass on any product code) ----------------

@pytest.fixture
def helper(fake):
    assert fake.cli("volume", "create", "-s", "1G", "v1").returncode == 0
    run = fake.cli("run", "-d", "--name", "h1", "--network", "none", "-v", "v1:/workspace",
                   TAG, "sh", "-c", "sleep 3600")
    assert run.returncode == 0, run.stderr
    return fake.volume_dir("v1")


def test_fake_fresh_volume_has_a_rootowned_lost_found_the_old_wipe_cannot_remove(
        fake, helper):
    assert (helper / LF).is_dir()
    done = fake.cli("exec", "h1", "find", "/workspace", "-mindepth", "1", "-delete")
    assert done.returncode != 0
    err = done.stderr.decode()
    assert "/workspace/lost+found" in err and "Permission denied" in err
    assert str(helper) not in err, "host paths are rewritten back to /workspace"
    assert (helper / LF).is_dir()


def test_fake_plain_tar_of_the_volume_fails_on_lost_found_and_chown_too(fake, helper):
    (helper / "a.txt").write_text("a\n")
    tar = fake.cli("exec", "h1", "tar", "-cf", "-", "-C", "/workspace", ".")
    assert tar.returncode == 2 and "./lost+found" in tar.stderr.decode()
    chown = fake.cli("exec", "h1", "chown", "-R", "1000:1000", "/workspace")
    assert chown.returncode != 0 and "lost+found" in chown.stderr.decode()
    ok = fake.cli("exec", "h1", "chown", "-R", "1000:1000", "/workspace/a.txt")
    assert ok.returncode == 0, ok.stderr


def test_fake_root_exec_can_remove_lost_found_but_not_an_immutable_path(fake, helper):
    (helper / "stuck.txt").write_text("s\n")
    fake.lock("v1", "stuck.txt", "immutable")
    done = fake.cli("exec", "-u", "0", "h1", "find", "/workspace", "-mindepth", "1", "-delete")
    assert done.returncode != 0 and "stuck.txt" in done.stderr.decode()
    assert not (helper / LF).exists()
    assert (helper / "stuck.txt").exists()


def test_fake_gnu_exclude_is_unanchored_but_dot_slash_only_matches_the_root(fake, helper):
    (helper / "sub" / LF).mkdir(parents=True)
    (helper / "sub" / LF / "g.txt").write_text("g\n")
    import io
    import tarfile

    def names(*extra: str) -> list[str]:
        done = fake.cli("exec", "h1", "tar", "-cf", "-", *extra, "-C", "/workspace", ".")
        assert done.returncode == 0, done.stderr
        with tarfile.open(fileobj=io.BytesIO(done.stdout)) as archive:
            return [m.name.rstrip("/") for m in archive]

    kept = names("--exclude=./lost+found")
    assert "./sub/lost+found/g.txt" in kept and "./lost+found" not in kept
    both = names("--exclude=lost+found")
    assert not any("lost+found" in n for n in both)


def test_fake_exec_cannot_write_outside_the_volume(fake, helper, tmp_path):
    target = tmp_path / "escape.txt"
    fake.cli("exec", "-u", "0", "h1", "sh", "-c", f"echo x > {target}; rm -rf {tmp_path}/decoy")
    assert not target.exists()


# --- 1. copy_in succeeds past the volume-root lost+found, and still wipes the rest ----

def test_copy_in_succeeds_on_a_fresh_volume_holding_a_rootowned_lost_found(
        backend, vm, vol, worktree):
    assert (vol / LF).is_dir()
    manifest = backend.copy_in(vm)
    assert set(manifest) == {"src/a.py", "src/b.py", "tests/test_a.py", "README.md"}
    assert files(vol) == host_files(worktree)
    assert vm.baseline is manifest


def test_copy_in_removes_every_stale_entry_other_than_the_volume_root_lost_found(
        backend, vm, vol, worktree):
    stale = {
        "stale.txt": "s", ".hidden": "h", "olddir/nested/deep.txt": "d",
        "lost+found.bak": "b", "lost+found2/x.txt": "x", "xlost+found/y.txt": "y",
        "sub/lost+found/old.txt": "o", "src/old_worker.py": "w",
    }
    for rel, text in stale.items():
        (vol / rel).parent.mkdir(parents=True, exist_ok=True)
        (vol / rel).write_text(text)
    (vol / "stale-link").symlink_to("../../outside")
    (vol / "emptydir").mkdir()
    backend.copy_in(vm)
    assert tree(vol) == {**dict.fromkeys(("src", "tests")),
                         **host_files(worktree)}


def test_a_second_copy_in_on_the_same_slot_drops_the_first_runs_worker_files(
        backend, vm, vol, worktree):
    backend.copy_in(vm)
    (vol / "src" / "worker_new.py").write_text("new\n")
    (vol / "src" / "a.py").write_text("changed\n")
    (vol / "scratch").mkdir()
    (vol / "scratch" / "notes.txt").write_text("n\n")
    backend.copy_in(vm)
    assert files(vol) == host_files(worktree)
    assert not (vol / "scratch").exists()


# --- 2. lost+found never reaches the worktree and never counts as a change ------------

def test_copy_out_applies_the_workers_change_and_ignores_the_rootowned_lost_found(
        backend, vm, vol, worktree):
    backend.copy_in(vm)
    (vol / "src" / "a.py").write_text("print('changed')\n")
    report = backend.copy_out(vm, allowed_write_paths=["src/**"])
    assert report.applied == ["src/a.py"]
    assert report.refused == {}
    assert (worktree / "src" / "a.py").read_text() == "print('changed')\n"
    assert not (worktree / LF).exists()


@pytest.mark.parametrize("allowed", [["**"], ["src/**"], ["lost+found/**", "**"]])
def test_an_untouched_volume_copies_out_nothing_with_lost_found_present(
        backend, vm, worktree, allowed):
    backend.copy_in(vm)
    before = host_files(worktree)
    report = backend.copy_out(vm, allowed_write_paths=allowed)
    assert report.applied == []
    assert report.refused == {}
    assert host_files(worktree) == before
    assert not (worktree / LF).exists()


def test_a_lost_found_below_the_volume_root_is_an_ordinary_path_on_copy_out(
        backend, vm, vol, worktree):
    backend.copy_in(vm)
    (vol / "src" / LF).mkdir()
    (vol / "src" / LF / "kept.py").write_text("kept\n")
    report = backend.copy_out(vm, allowed_write_paths=["src/**"])
    assert report.applied == ["src/lost+found/kept.py"]
    assert report.refused == {}
    assert (worktree / "src" / LF / "kept.py").read_text() == "kept\n"


def test_restore_protected_works_with_the_rootowned_lost_found(backend, vm, vol, worktree):
    backend.copy_in(vm)
    (vol / "tests" / "test_a.py").write_text("def test_a():\n    assert False\n")
    (vol / "src" / "a.py").write_text("worker edit\n")
    backend.restore_protected(vm, ["tests/**"])
    assert (vol / "tests" / "test_a.py").read_bytes() == \
        (worktree / "tests" / "test_a.py").read_bytes()
    assert (vol / "src" / "a.py").read_text() == "worker edit\n"


# --- 4. files a worker puts inside the volume-root lost+found: never copied, reported --

@pytest.mark.parametrize("allowed", [["**"], ["lost+found/**", "src/**"]])
def test_worker_files_in_the_volume_root_lost_found_are_never_copied_out_but_reported(
        backend, vm, vol, worktree, fake, allowed):
    backend.copy_in(vm)
    # This volume's lost+found is writable (not root-owned), so the worker filled it.
    fake.unlock(vm.volume, LF)
    (vol / LF / "deep").mkdir(parents=True, exist_ok=True)
    (vol / LF / "evil.py").write_text("evil\n")
    (vol / LF / "deep" / "x.txt").write_text("x\n")
    (vol / "src" / "a.py").write_text("print('changed')\n")
    report = backend.copy_out(vm, allowed_write_paths=allowed)
    assert not (worktree / LF).exists()
    assert not any(under_lf(rel) for rel in report.applied)
    assert "src/a.py" in report.applied
    assert (worktree / "src" / "a.py").read_text() == "print('changed')\n"
    assert any(under_lf(rel) for rel in report.refused), report.refused
    assert not any(not under_lf(rel) for rel in report.refused), report.refused


# --- 3. any other wipe failure still fails closed ------------------------------------

def _assert_copy_in_failed(backend, vm):
    with pytest.raises(IsolationError) as err:
        backend.copy_in(vm)
    assert err.value.reason == "copy_in_failed"
    assert vm.baseline is None


@pytest.mark.parametrize(("rel", "locked"), [
    ("stuck.txt", "stuck.txt"),
    ("stuckdir/f.txt", "stuckdir"),
    ("sub/lost+found/f.txt", "sub/lost+found"),
    ("lost+found.old/f.txt", "lost+found.old"),
])
def test_an_undeletable_path_other_than_the_volume_root_lost_found_fails_copy_in(
        backend, vm, vol, fake, rel, locked):
    (vol / rel).parent.mkdir(parents=True, exist_ok=True)
    (vol / rel).write_text("stale\n")
    fake.lock(vm.volume, locked, "immutable")
    _assert_copy_in_failed(backend, vm)


@pytest.mark.parametrize("rel", ["sub/lost+found", "lost+found.old",
                                 "xlost+found", "a/b/lost+found"])
def test_a_rootowned_lost_found_anywhere_but_the_volume_root_is_wiped_or_fails(
        backend, vm, vol, fake, rel):
    (vol / rel).mkdir(parents=True)
    (vol / rel / "old.txt").write_text("old\n")
    fake.lock(vm.volume, rel, "rootowned")
    try:
        backend.copy_in(vm)
    except IsolationError as exc:
        assert exc.reason == "copy_in_failed"
        assert vm.baseline is None
        return
    assert not (vol / rel).exists(), f"{rel} survived the wipe and copy_in still succeeded"
    assert not (vol / rel.split("/")[0]).exists()


def test_the_volume_root_lost_found_does_not_mask_another_failure_in_the_same_wipe(
        backend, vm, vol, fake):
    assert (vol / LF).is_dir()
    (vol / "keep-me").mkdir()
    (vol / "keep-me" / "f.txt").write_text("f\n")
    fake.lock(vm.volume, "keep-me", "immutable")
    _assert_copy_in_failed(backend, vm)
    assert (vol / "keep-me" / "f.txt").exists()

