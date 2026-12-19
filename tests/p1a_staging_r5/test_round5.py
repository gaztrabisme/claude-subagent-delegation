from __future__ import annotations

import os
import subprocess
import sys
from collections.abc import Iterator
from pathlib import Path

import pytest

from subagent.staging import StagingError, copy_in, copy_out


def _fs_insensitive(base: Path) -> bool:
    probe = base / "CaseProbe"
    probe.write_text("x")
    try:
        return (base / "caseprobe").exists()
    finally:
        probe.unlink()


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
         "-volname", "csr5", "-type", "SPARSE", str(image)],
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


def _make(base: Path, files: dict[str, str], staged_root: Path | None = None):
    src, dst = base / "src", base / "dst"
    staged = (staged_root or base) / "staged"
    for d in (src, staged, dst):
        d.mkdir()
    for rel, text in files.items():
        for root in (src, dst):
            (root / rel).parent.mkdir(parents=True, exist_ok=True)
            (root / rel).write_text(text)
    return staged, dst, copy_in(src, staged, tracked_only=False)


def _files(root: Path) -> dict[str, str]:
    out: dict[str, str] = {}
    for d, _, fs in os.walk(root):
        for f in fs:
            p = Path(d) / f
            out[str(p.relative_to(root))] = p.read_text()
    return out


def _run(staged, dst, base, **kw):
    try:
        return copy_out(staged, dst, base, **kw)
    except StagingError:
        return None


def _payload_survives(dst: Path, payload: str) -> bool:
    return payload in _files(dst).values()


# ---- N4-1: a refused change on a baseline path must not stop the collision check ----

def test_refused_modify_then_case_variant_write_does_not_overwrite(
    tmp_path: Path, cs_volume: Path
) -> None:
    staged, dst, base = _make(tmp_path, {"foo.py": "orig\n"}, cs_volume)
    (staged / "foo.py").write_text("changed\n")  # refused: not allowed
    (staged / "Foo.py").write_text("variant\n")  # allowed
    report = _run(staged, dst, base, allowed_write_paths=["Foo.py"])
    assert _files(dst).get("foo.py") == "orig\n"
    assert "variant\n" not in _files(dst).values()
    if report is not None:
        assert "Foo.py" not in report.applied


def test_refused_symlink_replacement_then_case_variant_write_does_not_overwrite(
    tmp_path: Path, cs_volume: Path
) -> None:
    staged, dst, base = _make(tmp_path, {"foo.py": "orig\n"}, cs_volume)
    (staged / "foo.py").unlink()
    os.symlink("elsewhere", staged / "foo.py")  # refused: staged symlink
    (staged / "Foo.py").write_text("variant\n")
    report = _run(staged, dst, base, allowed_write_paths=["Foo.py", "foo.py"])
    assert _files(dst).get("foo.py") == "orig\n"
    assert "variant\n" not in _files(dst).values()
    if report is not None:
        assert "Foo.py" not in report.applied


# ---- N4-2: delete plus colliding creates must not lose the file ----

def test_delete_with_two_colliding_creates_keeps_old_file(
    tmp_path: Path, cs_volume: Path
) -> None:
    staged, dst, base = _make(tmp_path, {"foo.py": "orig\n"}, cs_volume)
    (staged / "foo.py").unlink()
    (staged / "Foo.py").write_text("A\n")
    (staged / "FOO.py").write_text("B\n")
    report = _run(staged, dst, base, allowed_write_paths=["**"])
    assert _files(dst) == {"foo.py": "orig\n"}
    if report is not None:
        assert report.applied == []


# ---- N4-3 / N1: a delete whose fold-paired write is refused or fails keeps the file ----

def _rename_outcome(dst: Path, report, old: str, new: str, payload: str) -> None:
    assert _payload_survives(dst, payload), (_files(dst), report)
    if report is not None and new in report.refused:
        assert old not in report.applied, "delete applied although its write was refused"
        assert _files(dst).get(old) == payload


def test_case_rename_refused_by_glob_keeps_old_file(tmp_path: Path) -> None:
    staged, dst, base = _make(tmp_path, {"src/foo.py": "payload\n"})
    os.rename(staged / "src/foo.py", staged / "src/Foo.py")
    report = _run(staged, dst, base, allowed_write_paths=["src/foo.py"])
    _rename_outcome(dst, report, "src/foo.py", "src/Foo.py", "payload\n")
    assert report is not None and "src/Foo.py" in report.refused


def test_case_rename_to_symlink_keeps_old_file(tmp_path: Path) -> None:
    staged, dst, base = _make(tmp_path, {"foo.py": "payload\n"})
    (staged / "foo.py").unlink()
    os.symlink("elsewhere", staged / "Foo.py")
    report = _run(staged, dst, base, allowed_write_paths=["**"])
    _rename_outcome(dst, report, "foo.py", "Foo.py", "payload\n")
    assert report is not None and "Foo.py" in report.refused


def test_case_rename_over_size_cap_keeps_old_file(tmp_path: Path) -> None:
    staged, dst, base = _make(tmp_path, {"foo.py": "payload\n"})
    (staged / "foo.py").unlink()
    (staged / "Foo.py").write_text("x" * 200)
    report = _run(staged, dst, base, allowed_write_paths=["**"], max_file_bytes=64)
    _rename_outcome(dst, report, "foo.py", "Foo.py", "payload\n")
    assert report is not None and "Foo.py" in report.refused


def test_case_rename_of_long_name_keeps_a_copy(tmp_path: Path) -> None:
    old, new = "x" * 230, "X" * 230
    staged, dst, base = _make(tmp_path, {old: "payload\n"})
    os.rename(staged / old, staged / new)
    report = _run(staged, dst, base, allowed_write_paths=["**"])
    assert _payload_survives(dst, "payload\n"), (list(_files(dst)), report)


def test_directory_swapped_for_file_never_loses_both(tmp_path: Path) -> None:
    staged, dst, base = _make(tmp_path, {"p/q": "payload\n"})
    (staged / "p/q").unlink()
    (staged / "p").rmdir()
    (staged / "p").write_text("file\n")
    _run(staged, dst, base, allowed_write_paths=["**"])
    files = _files(dst)
    assert files.get("p") == "file\n" or files.get("p/q") == "payload\n", files


# ---- regression guard (no new false positives) ----

def test_new_file_in_case_variant_directory_is_not_a_collision(
    tmp_path: Path, cs_volume: Path
) -> None:
    staged, dst, base = _make(tmp_path, {"src/x.py": "orig\n"}, cs_volume)
    (staged / "Src").mkdir()
    (staged / "Src/new.py").write_text("n\n")
    report = copy_out(staged, dst, base, allowed_write_paths=["**"])
    assert "Src/new.py" in report.applied
    assert _files(dst).get("src/x.py") == "orig\n"
    assert "n\n" in _files(dst).values()
