"""Round 7: reviewer repros N6-1 / N6-2.

N6-1: a fold rename (foo.py -> Foo.py) must never clobber a distinct file already at
the new spelling on a case-sensitive dst. N6-2: if the content replace fails after a
fold rename, the rename is undone: the old spelling holds the old content, no hidden
entries and no new directories remain.
"""
from __future__ import annotations

import contextlib
import os
import subprocess
import sys
from collections.abc import Iterator
from pathlib import Path

import pytest

from subagent.staging import CopyOutReport, StagingError, copy_in, copy_out


def _fs_insensitive(base: Path) -> bool:
    probe = base / "CaseProbe"
    probe.write_text("x")
    try:
        return (base / "caseprobe").exists()
    finally:
        probe.unlink()


@pytest.fixture
def host(tmp_path: Path) -> Path:
    if not _fs_insensitive(tmp_path):
        pytest.skip("temp filesystem is case-sensitive")
    return tmp_path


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
         "-volname", "csr7", "-type", "SPARSE", str(image)],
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


def _dirs(root: Path) -> set[str]:
    return {
        str((Path(d) / n).relative_to(root))
        for d, ns, _ in os.walk(root)
        for n in ns
    }


def _all_names(root: Path) -> set[str]:
    return {n for _, ns, fs in os.walk(root) for n in (*ns, *fs)}


def _hidden_leftovers(dst: Path, names_before: set[str]) -> list[str]:
    out = []
    for d, ns, fs in os.walk(dst):
        for n in (*ns, *fs):
            if n in names_before:
                continue
            if n.startswith(".") or n.endswith((".bak", ".old", ".tmp")):
                out.append(str((Path(d) / n).relative_to(dst)))
    return sorted(out)


def _run(staged: Path, dst: Path, base, **kw) -> CopyOutReport | None:
    try:
        return copy_out(staged, dst, base, **kw)
    except StagingError:
        return None


def _inject(monkeypatch: pytest.MonkeyPatch, fn: str, nth: int, exc: BaseException):
    real = getattr(os, fn)
    state = {"n": 0}

    def wrapper(*a, **k):
        state["n"] += 1
        if state["n"] == nth:
            raise exc
        return real(*a, **k)

    monkeypatch.setattr(os, fn, wrapper)
    return state


# ---- (1)/(2) N6-1: rename onto a distinct existing file ----

def test_rename_onto_host_added_file_is_refused(cs_volume: Path) -> None:
    staged, dst, base = _make(cs_volume, {"foo.py": "old\n"})
    (dst / "Foo.py").write_text("host\n")  # added after copy_in
    os.rename(staged / "foo.py", staged / "Foo.py")
    (staged / "Foo.py").write_text("new\n")
    before = _files(dst)
    report = _run(staged, dst, base, allowed_write_paths=["**"])
    assert _files(dst) == before, (_files(dst), report)
    assert report is not None and "Foo.py" in report.refused, report
    assert "Foo.py" not in report.applied and "foo.py" not in report.applied
    assert _hidden_leftovers(dst, set()) == []


def test_rename_onto_hardlinked_file_is_refused(cs_volume: Path) -> None:
    staged, dst, base = _make(cs_volume, {"foo.py": "old\n"})
    outside = cs_volume / "outside.txt"
    outside.write_text("linked\n")
    os.link(outside, dst / "Foo.py")
    os.rename(staged / "foo.py", staged / "Foo.py")
    (staged / "Foo.py").write_text("new\n")
    before = _files(dst)
    report = _run(staged, dst, base, allowed_write_paths=["**"])
    assert _files(dst) == before, (_files(dst), report)
    assert outside.read_text() == "linked\n"
    assert report is not None and "Foo.py" in report.refused, report
    assert "foo.py" not in report.applied
    assert _hidden_leftovers(dst, set()) == []


# ---- (3) baseline {foo.py, Foo.py}: delete one, edit the other, fail at replace ----

def _pair_setup(cs_volume: Path):
    staged, dst, base = _make(cs_volume, {"foo.py": "old1\n", "Foo.py": "old2\n"})
    (staged / "foo.py").unlink()
    (staged / "Foo.py").write_text("new2\n")
    return staged, dst, base


def _assert_pair_safe(dst: Path, report, names_before: set[str], allow_tmp: bool) -> None:
    files = _files(dst)
    left = _hidden_leftovers(dst, names_before)
    visible = {p: c for p, c in files.items() if p not in left}
    assert visible.get("Foo.py") in ("old2\n", "new2\n"), (files, report)
    if "foo.py" in visible:
        assert visible["foo.py"] == "old1\n", files
    else:
        assert report is not None and "foo.py" in report.applied, (files, report)
    if allow_tmp:
        assert len(left) <= 1 and all(n.endswith(".tmp") for n in left), left
    else:
        assert left == [], left
    assert _dirs(dst) == set()


@pytest.mark.parametrize("nth", [1, 2])
def test_pair_oserror_at_replace_loses_nothing(
    cs_volume: Path, monkeypatch: pytest.MonkeyPatch, nth: int
) -> None:
    staged, dst, base = _pair_setup(cs_volume)
    names_before = _all_names(dst)
    _inject(monkeypatch, "replace", nth, OSError(5, "injected"))
    report = _run(staged, dst, base, allowed_write_paths=["**"])
    monkeypatch.undo()
    _assert_pair_safe(dst, report, names_before, allow_tmp=False)


@pytest.mark.parametrize("nth", [1, 2])
def test_pair_keyboard_interrupt_at_replace_loses_nothing(
    cs_volume: Path, monkeypatch: pytest.MonkeyPatch, nth: int
) -> None:
    staged, dst, base = _pair_setup(cs_volume)
    names_before = _all_names(dst)
    _inject(monkeypatch, "replace", nth, KeyboardInterrupt())
    report = None
    with contextlib.suppress(KeyboardInterrupt):
        report = copy_out(staged, dst, base, allowed_write_paths=["**"])
    monkeypatch.undo()
    _assert_pair_safe(dst, report, names_before, allow_tmp=True)


# ---- (4) N6-2: failed content replace after a rename restores the old spelling ----

def test_cs_rename_then_replace_failure_restores_old_spelling(
    cs_volume: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    staged, dst, base = _make(cs_volume, {"foo.py": "old\n"})
    os.rename(staged / "foo.py", staged / "Foo.py")
    (staged / "Foo.py").write_text("new\n")
    names_before = _all_names(dst)
    before, dirs_before = _files(dst), _dirs(dst)
    _inject(monkeypatch, "replace", 1, OSError(5, "injected"))
    report = _run(staged, dst, base, allowed_write_paths=["**"])
    monkeypatch.undo()
    assert _files(dst) == before == {"foo.py": "old\n"}, (_files(dst), report)
    assert _dirs(dst) == dirs_before
    assert _hidden_leftovers(dst, names_before) == []
    if report is not None:
        assert "foo.py" not in report.applied and "Foo.py" not in report.applied


def test_cross_dir_rename_then_replace_failure_restores_old_spelling(
    host: Path, cs_volume: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # dst is case-insensitive (A/foo.py); the worker's staged tree (case-sensitive)
    # moves it to a/foo.py.
    staged, dst, base = _make(host, {"A/foo.py": "old\n"}, cs_volume)
    (staged / "a").mkdir()
    os.rename(staged / "A" / "foo.py", staged / "a" / "foo.py")
    os.rmdir(staged / "A")
    (staged / "a" / "foo.py").write_text("new\n")
    names_before = _all_names(dst)
    before, dirs_before = _files(dst), _dirs(dst)
    _inject(monkeypatch, "replace", 1, OSError(5, "injected"))
    report = _run(staged, dst, base, allowed_write_paths=["**"])
    monkeypatch.undo()
    assert _files(dst) == before == {"A/foo.py": "old\n"}, (_files(dst), report)
    assert _dirs(dst) == dirs_before == {"A"}
    assert _hidden_leftovers(dst, names_before) == []
    if report is not None:
        assert "A/foo.py" not in report.applied and "a/foo.py" not in report.applied
