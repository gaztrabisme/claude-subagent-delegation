from __future__ import annotations

import os
import subprocess
import sys
import unicodedata
from collections.abc import Iterator
from pathlib import Path
from types import SimpleNamespace

import pytest

from subagent.staging import StagingError, copy_in, copy_out

NFC = unicodedata.normalize("NFC", "é.py")
NFD = unicodedata.normalize("NFD", "é.py")


def _fs_insensitive(base: Path) -> bool:
    probe = base / "CaseProbe"
    probe.write_text("x")
    try:
        return (base / "caseprobe").exists()
    finally:
        probe.unlink()


def _nfc_insensitive(base: Path) -> bool:
    probe = base / NFC
    probe.write_text("x")
    try:
        return (base / NFD).exists()
    finally:
        probe.unlink()


@pytest.fixture
def host(tmp_path: Path) -> Path:
    if not _fs_insensitive(tmp_path):
        pytest.skip("temp filesystem is case-sensitive")
    return tmp_path


def _setup(base: Path, files: dict[str, str]):
    src, staged, dst = base / "src", base / "staged", base / "dst"
    for d in (src, staged, dst):
        d.mkdir()
    for rel, text in files.items():
        for root in (src, dst):
            (root / rel).parent.mkdir(parents=True, exist_ok=True)
            (root / rel).write_text(text)
    return src, staged, dst, copy_in(src, staged, tracked_only=False)


def _names(root: Path) -> list[str]:
    return sorted(
        os.path.join(d, f)[len(str(root)) + 1:]
        for d, _, fs in os.walk(root)
        for f in fs
    )


def test_case_only_rename_keeps_file(host: Path) -> None:
    _, staged, dst, base = _setup(host, {"foo.py": "payload\n"})
    os.rename(staged / "foo.py", staged / "Foo.py")
    report = copy_out(staged, dst, base, allowed_write_paths=["**"])
    assert _names(dst) == ["Foo.py"], (report.applied, report.refused)
    assert (dst / "Foo.py").read_text() == "payload\n"


def test_case_only_rename_in_subdir_keeps_file(host: Path) -> None:
    _, staged, dst, base = _setup(host, {"pkg/mod.py": "m\n"})
    os.rename(staged / "pkg" / "mod.py", staged / "pkg" / "Mod.py")
    copy_out(staged, dst, base, allowed_write_paths=["pkg/**"])
    assert _names(dst) == ["pkg/Mod.py"]
    assert (dst / "pkg" / "Mod.py").read_text() == "m\n"


def test_nfc_to_nfd_rename_keeps_file(host: Path) -> None:
    if not _nfc_insensitive(host):
        pytest.skip("temp filesystem is normalisation-sensitive")
    _, staged, dst, base = _setup(host, {NFC: "payload\n"})
    os.rename(staged / NFC, staged / NFD)
    copy_out(staged, dst, base, allowed_write_paths=["**"])
    names = _names(dst)
    assert len(names) == 1
    assert (dst / names[0]).read_text() == "payload\n"


def test_nfd_to_nfc_rename_keeps_file(host: Path) -> None:
    if not _nfc_insensitive(host):
        pytest.skip("temp filesystem is normalisation-sensitive")
    _, staged, dst, base = _setup(host, {NFD: "payload\n"})
    os.rename(staged / NFD, staged / NFC)
    copy_out(staged, dst, base, allowed_write_paths=["**"])
    names = _names(dst)
    assert len(names) == 1
    assert (dst / names[0]).read_text() == "payload\n"


def test_deletes_applied_before_writes(host: Path) -> None:
    _, staged, dst, base = _setup(host, {"z_old.txt": "old\n", "keep.txt": "k\n"})
    (staged / "z_old.txt").unlink()
    (staged / "a_new.txt").write_text("new\n")
    report = copy_out(staged, dst, base, allowed_write_paths=["**"])
    assert set(report.applied) == {"z_old.txt", "a_new.txt"}
    assert report.applied.index("z_old.txt") < report.applied.index("a_new.txt")


@pytest.fixture
def cs_volume(tmp_path: Path) -> Iterator[Path]:
    if sys.platform != "darwin":
        plain = tmp_path / "csplain"
        plain.mkdir()
        if _fs_insensitive(plain):
            pytest.skip("needs a case-sensitive staged volume")
        yield plain
        return
    image = tmp_path / "cs.sparseimage"
    mount = tmp_path / "csmnt"
    mount.mkdir()
    made = subprocess.run(
        ["hdiutil", "create", "-size", "20m", "-fs", "Case-sensitive APFS",
         "-volname", "csr4", "-type", "SPARSE", str(image)],
        capture_output=True,
    )
    if made.returncode != 0:
        pytest.skip("cannot create case-sensitive image")
    attached = subprocess.run(
        ["hdiutil", "attach", str(image), "-mountpoint", str(mount)],
        capture_output=True,
    )
    if attached.returncode != 0:
        pytest.skip("cannot attach case-sensitive image")
    try:
        yield mount
    finally:
        subprocess.run(["hdiutil", "detach", str(mount), "-force"], capture_output=True)


def _assert_collision_refused(report, dst: Path, before: list[str], paths: set[str]) -> None:
    assert not (paths <= set(report.applied)), "both colliding paths reported applied"
    assert not (set(report.applied) & paths), report.applied
    assert paths <= set(report.refused), report.refused
    for path in paths:  # refused for the collision, not for an I/O or scan error
        assert "collid" in report.refused[path].lower(), report.refused[path]
    assert _names(dst) == before


def test_two_creates_colliding_after_fold_refused(tmp_path: Path, cs_volume: Path) -> None:
    src = tmp_path / "src"
    dst = tmp_path / "dst"
    src.mkdir()
    dst.mkdir()
    (src / "a.txt").write_text("a\n")
    (dst / "a.txt").write_text("a\n")
    staged = cs_volume / "staged"
    staged.mkdir()
    base = copy_in(src, staged, tracked_only=False)
    (staged / "New.py").write_text("one\n")
    (staged / "new.py").write_text("two\n")
    before = _names(dst)
    try:
        report = copy_out(staged, dst, base, allowed_write_paths=["**"])
    except StagingError as exc:
        assert "collid" in str(exc).lower(), str(exc)
        assert _names(dst) == before
        return
    _assert_collision_refused(report, dst, before, {"New.py", "new.py"})


def test_create_colliding_with_baseline_path_refused(tmp_path: Path, cs_volume: Path) -> None:
    src = tmp_path / "src"
    dst = tmp_path / "dst"
    src.mkdir()
    dst.mkdir()
    for root in (src, dst):
        (root / "foo.py").write_text("orig\n")
    staged = cs_volume / "staged"
    staged.mkdir()
    base = copy_in(src, staged, tracked_only=False)
    (staged / "foo.py").write_text("changed\n")
    (staged / "Foo.py").write_text("other\n")
    before = _names(dst)
    try:
        report = copy_out(staged, dst, base, allowed_write_paths=["**"])
    except StagingError as exc:
        assert "collid" in str(exc).lower(), str(exc)
        assert _names(dst) == before
        assert (dst / "foo.py").read_text() == "orig\n"
        return
    _assert_collision_refused(report, dst, before, {"Foo.py", "foo.py"})


def _stage_both_spellings(staged: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Make `staged` hold two distinct files named NFC ("one") and NFD ("two").

    On a staged volume that keeps both spellings apart (Linux) two real files are
    written. On macOS APFS, which merges them, the NFC file is real, and the NFD one is
    backed by a real file `.bk_two` inside `staged` (so its path is under the staged
    root, like a genuine entry). The OS-level listing of `staged` (`os.scandir`) hides
    `.bk_two` and yields a second entry named NFD whose `.path` is that file and whose
    `.stat()` is its real stat. Nothing in staging.py is patched: the scan, the
    O_NOFOLLOW open, hashing, the collision check and copy_out run as shipped.
    """
    probe = staged / "probe_\u00e9"
    probe.write_text("x")
    keeps_apart = not (staged / unicodedata.normalize("NFD", "probe_\u00e9")).exists()
    probe.unlink()
    (staged / NFC).write_text("one\n")
    if keeps_apart:
        (staged / NFD).write_text("two\n")
        return
    backing = staged / ".bk_two"
    backing.write_text("two\n")
    real_scandir = os.scandir
    staged_root = os.fspath(staged)

    class _Listing:
        def __init__(self, directory):
            self._real = real_scandir(directory)

        def __enter__(self):
            entries = [e for e in self._real.__enter__() if e.name != ".bk_two"]
            entries.append(
                SimpleNamespace(
                    name=NFD,
                    path=os.fspath(backing),
                    stat=lambda follow_symlinks=True: os.stat(
                        backing, follow_symlinks=follow_symlinks
                    ),
                )
            )
            return iter(entries)

        def __exit__(self, *exc):
            return self._real.__exit__(*exc)

    def patched_scandir(directory="."):
        if os.fspath(directory) == staged_root:
            return _Listing(directory)
        return real_scandir(directory)

    monkeypatch.setattr(os, "scandir", patched_scandir)


def test_nfc_nfd_creates_colliding_refused(
    cs_volume: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    src = tmp_path / "src"
    dst = tmp_path / "dst"
    src.mkdir()
    dst.mkdir()
    (src / "a.txt").write_text("a\n")
    (dst / "a.txt").write_text("a\n")
    staged = cs_volume / "staged"
    staged.mkdir()
    base = copy_in(src, staged, tracked_only=False)
    _stage_both_spellings(staged, monkeypatch)
    before = _names(dst)
    try:
        report = copy_out(staged, dst, base, allowed_write_paths=["**"])
    except StagingError as exc:
        assert "collid" in str(exc).lower(), str(exc)
        assert _names(dst) == before
        return
    _assert_collision_refused(report, dst, before, {NFC, NFD})
