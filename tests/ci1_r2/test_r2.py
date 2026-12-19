"""CI-1 r2: fold-aware volume-root lost+found in copy_out, no lost+found in the host stage,
the same rule in restore_protected, and ownership/mode flags on the root helper. SPEC.md."""

from __future__ import annotations

import json
import os
import stat
import unicodedata
from pathlib import Path

import pytest

from tests.conftest import git_add_all

from .conftest import new_slot

LF = "lost+found"
ALLOW_ALL = ["**"]


def fold(name: str) -> str:
    return unicodedata.normalize("NFC", name).casefold()


def root_is_lf(rel: str) -> bool:
    """Whether rel's first component folds to lost+found."""
    return fold(rel.strip("/").split("/")[0]) == LF


@pytest.fixture
def vm(backend, worktree):
    return new_slot(backend, worktree)


@pytest.fixture
def vol(fake, vm) -> Path:
    return fake.volume_dir(vm.volume)


@pytest.fixture
def ready(backend, vm, vol, fake):
    """copy_in done; the volume-root lost+found is whatever the product left; unlocked so
    the test can put worker content there."""
    backend.copy_in(vm)
    fake.unlock(vm.volume, LF)
    return vm


def assert_no_lf_anywhere(worktree: Path, report, staged: list[list[str]]) -> None:
    assert not [p.name for p in worktree.iterdir() if fold(p.name) == LF]
    assert not [rel for rel in report.applied if root_is_lf(rel)], report.applied
    assert staged, "copy_out never reached the staging tree"
    for listing in staged:
        assert not [rel for rel in listing if root_is_lf(rel)], listing


def reported_as(report, spelling: str) -> bool:
    """A refusal key whose first component is exactly `spelling` (its own name)."""
    return any(rel.strip("/").split("/")[0] == spelling for rel in report.refused)


# --- 1 + 2. fold-aware rule in copy_out; nothing lands in the stage --------------------

def _make(vol: Path, spelling: str, kind: str) -> None:
    target = vol / spelling
    if kind == "dir_with_file":
        target.mkdir()
        (target / "x.py").write_text("pwn\n")
    elif kind == "file":
        target.write_text("pwn\n")
    elif kind == "symlink":
        target.symlink_to("src/a.py")
    elif kind == "empty_dir":
        target.mkdir()


@pytest.mark.parametrize(("spelling", "kind"), [
    ("LOST+FOUND", "dir_with_file"),
    ("Lost+Found", "dir_with_file"),
    ("Lost+Found", "file"),
    ("Lost+Found", "symlink"),
    ("Lost+Found", "empty_dir"),
    ("LOST+FOUND", "empty_dir"),
    ("lost+found", "file"),
    ("lost+found", "symlink"),
    ("lost+found", "dir_with_file"),
])
def test_a_root_entry_folding_to_lost_found_is_refused_under_its_own_name(
        backend, ready, vol, worktree, staged, spelling, kind):
    if (vol / LF).exists():
        (vol / LF).rmdir()
    _make(vol, spelling, kind)
    (vol / "src" / "a.py").write_text("print('changed')\n")
    report = backend.copy_out(ready, allowed_write_paths=ALLOW_ALL)
    assert reported_as(report, spelling), report.refused
    assert not [r for r in report.refused if not root_is_lf(r)], report.refused
    assert "src/a.py" in report.applied
    assert_no_lf_anywhere(worktree, report, staged)


def test_an_exact_empty_lost_found_directory_is_dropped_silently_and_never_staged(
        backend, ready, vol, worktree, staged):
    (vol / LF).mkdir(exist_ok=True)
    report = backend.copy_out(ready, allowed_write_paths=ALLOW_ALL)
    assert report.applied == []
    assert report.refused == {}
    assert_no_lf_anywhere(worktree, report, staged)


def test_a_filled_exact_lost_found_is_reported_and_its_directory_is_never_staged(
        backend, ready, vol, worktree, staged):
    (vol / LF).mkdir(exist_ok=True)
    (vol / LF / "w.txt").write_text("w\n")
    report = backend.copy_out(ready, allowed_write_paths=ALLOW_ALL)
    assert reported_as(report, LF), report.refused
    assert_no_lf_anywhere(worktree, report, staged)


def test_ext4_twin_LOST_FOUND_beside_lost_found_never_lands_as_lost_found(
        backend, ready, vol, worktree, fake, staged):
    # ext4 holds both spellings; a case-insensitive host stage must not merge them.
    if (vol / LF).exists():
        (vol / LF).rmdir()
    fake.scenario(r2_extra_members=[
        {"name": "./lost+found/", "type": "dir"},
        {"name": "./LOST+FOUND/", "type": "dir"},
        {"name": "./LOST+FOUND/pwn.py", "data": "pwn\n"},
    ])
    report = backend.copy_out(ready, allowed_write_paths=["lost+found/**", "LOST+FOUND/**",
                                                          "**"])
    assert reported_as(report, "LOST+FOUND"), report.refused
    assert not (worktree / LF / "pwn.py").exists()
    assert_no_lf_anywhere(worktree, report, staged)


def test_two_spellings_of_root_lost_found_are_a_fold_collision_both_refused(
        backend, ready, vol, worktree, fake, staged):
    if (vol / LF).exists():
        (vol / LF).rmdir()
    fake.scenario(r2_extra_members=[
        {"name": "./lost+found/", "type": "dir"},
        {"name": "./Lost+Found/", "type": "dir"},
    ])
    report = backend.copy_out(ready, allowed_write_paths=ALLOW_ALL)
    assert reported_as(report, "Lost+Found"), report.refused
    assert reported_as(report, LF), report.refused
    assert_no_lf_anywhere(worktree, report, staged)


@pytest.mark.parametrize("rel", ["src/LOST+FOUND/x.py", "src/Lost+Found", "src/lost+found/y.py"])
def test_a_deeper_lost_found_in_any_case_stays_ordinary(
        backend, ready, vol, worktree, staged, rel):
    (vol / rel).parent.mkdir(parents=True, exist_ok=True)
    (vol / rel).write_text("kept\n")
    report = backend.copy_out(ready, allowed_write_paths=["src/**"])
    assert report.applied == [rel]
    assert report.refused == {}
    assert (worktree / rel).read_text() == "kept\n"


# --- 3. restore_protected never removes the volume-root lost+found ---------------------

def _rm_targets(fake) -> list[str]:
    out: list[str] = []
    for call in fake.subs("exec"):
        cmd = call["command"]
        if cmd and os.path.basename(cmd[0]) == "rm":
            out.extend(a for a in cmd[1:] if a.startswith("/workspace/"))
    return out


@pytest.mark.parametrize("spelling", ["lost+found", "Lost+Found", "LOST+FOUND"])
@pytest.mark.parametrize("protected", [["**"], ["tests/**", "lost+found", "lost+found/**",
                                                "Lost+Found/**", "LOST+FOUND/**"]])
def test_restore_protected_never_removes_the_volume_root_lost_found(
        backend, ready, vol, worktree, fake, spelling, protected):
    if (vol / LF).exists():
        (vol / LF).rmdir()
    (vol / spelling).mkdir()
    (vol / spelling / "w.txt").write_text("w\n")
    (vol / "tests" / "test_a.py").write_text("def test_a():\n    assert False\n")
    backend.restore_protected(ready, protected)
    assert (vol / "tests" / "test_a.py").read_bytes() == \
        (worktree / "tests" / "test_a.py").read_bytes()
    assert not (vol / spelling / "w.txt").exists()
    if spelling == LF:
        assert (vol / LF).is_dir() and not (vol / LF).is_symlink()
        assert [p.name for p in vol.iterdir() if fold(p.name) == LF] == [LF]
        assert "/workspace/lost+found" not in _rm_targets(fake)
    else:
        assert [p.name for p in vol.iterdir() if fold(p.name) == LF] == []


def test_restore_protected_keeps_an_empty_exact_lost_found(backend, ready, vol, worktree):
    (vol / LF).mkdir(exist_ok=True)
    (vol / "tests" / "test_a.py").write_text("broken\n")
    backend.restore_protected(ready, ["**"])
    assert (vol / LF).is_dir()
    assert (vol / "tests" / "test_a.py").read_bytes() == \
        (worktree / "tests" / "test_a.py").read_bytes()


# --- 4. ownership and mode flags on the root helper -----------------------------------

def _chowns(fake) -> list[list[str]]:
    return [c["command"] for c in fake.subs("exec")
            if c["command"] and os.path.basename(c["command"][0]) == "chown"]


def _extracts(fake) -> list[list[str]]:
    out = []
    for c in fake.subs("exec"):
        cmd = c["command"]
        if not cmd or os.path.basename(cmd[0]) != "tar":
            continue
        short = [a for a in cmd[1:] if a.startswith("-") and not a.startswith("--")]
        if "--extract" in cmd or any("x" in a[1:] for a in short):
            out.append(cmd)
    return out


def _assert_chown_portable(cmd: list[str]) -> None:
    """-h and -R both come before the owner operand (no reliance on GNU argument
    permutation), the owner is the worker user and the path is /workspace."""
    args = cmd[1:]
    owner_at = next(i for i, a in enumerate(args) if not a.startswith("-"))
    opts, operands = args[:owner_at], [a for a in args[owner_at:] if a != "--"]
    letters = "".join(a[1:] for a in opts if not a.startswith("--"))
    assert "h" in letters or "--no-dereference" in opts, cmd
    assert "R" in letters or "--recursive" in opts, cmd
    assert operands == ["1000:1000", "/workspace"], cmd


def test_copy_in_chown_never_dereferences_symlinks(backend, vm, fake):
    backend.copy_in(vm)
    chowns = _chowns(fake)
    assert chowns
    for cmd in chowns:
        _assert_chown_portable(cmd)


def test_restore_protected_chown_never_dereferences_symlinks(backend, ready, fake, vol):
    before = len(_chowns(fake))
    (vol / "tests" / "test_a.py").write_text("broken\n")
    backend.restore_protected(ready, ["tests/**"])
    chowns = _chowns(fake)[before:]
    assert chowns
    for cmd in chowns:
        _assert_chown_portable(cmd)


def test_root_tar_extracts_never_keep_the_archive_owner(backend, ready, fake, vol):
    (vol / "tests" / "test_a.py").write_text("broken\n")
    backend.restore_protected(ready, ["tests/**"])
    extracts = _extracts(fake)
    assert len(extracts) >= 2, "copy_in and restore_protected each extract once"
    for cmd in extracts:
        assert "--no-same-owner" in cmd, cmd


def _special(path: Path) -> int:
    return stat.S_IMODE(path.lstat().st_mode) & 0o7000


def _landed_setid(fake) -> list[str]:
    """Archive members with set-id/sticky bits a root GNU tar -x would have kept."""
    path = fake.state / "r2_setid.jsonl"
    if not path.exists():
        return []
    return [json.loads(line)["name"] for line in path.read_text().splitlines() if line]


def test_setid_bits_from_the_staged_tar_never_land_in_the_volume(
        backend, vm, vol, worktree, fake):
    tool = worktree / "src" / "tool.sh"
    tool.write_text("#!/bin/sh\n")
    tool.chmod(0o4755)
    if _special(tool) == 0:
        pytest.fail("host refused to set the setuid bit; the test cannot model the case")
    git_add_all(worktree)
    backend.copy_in(vm)
    assert (vol / "src" / "tool.sh").exists()
    assert _special(vol / "src" / "tool.sh") == 0
    assert _landed_setid(fake) == []


def test_setid_bits_never_land_through_restore_protected(backend, vm, vol, worktree, fake):
    tool = worktree / "tests" / "helper.sh"
    tool.write_text("#!/bin/sh\n")
    tool.chmod(0o4755)
    git_add_all(worktree)
    backend.copy_in(vm)
    (vol / "tests" / "helper.sh").write_text("worker\n")
    backend.restore_protected(vm, ["tests/**"])
    assert (vol / "tests" / "helper.sh").read_text() == "#!/bin/sh\n"
    assert _special(vol / "tests" / "helper.sh") == 0
    assert _landed_setid(fake) == []
