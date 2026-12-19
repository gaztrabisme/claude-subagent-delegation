"""Round 10: host atomic saves racing the hold (N9-1) and the commit (N9-2); a failed
put-back is reported (R7-1); our own hold/tmp names are not staged (R7-4); a hold works
without hard links (R7-3). Behaviour only."""
from __future__ import annotations

import os
import re
import subprocess
import sys
from collections.abc import Iterator
from pathlib import Path

import pytest

from subagent.staging import CopyOutReport, StagingError, copy_in, copy_out
from tests.conftest import git_add_all, git_init_repo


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
    for d, ds, fs in os.walk(root):
        ds[:] = [x for x in ds if x not in (".fseventsd", ".Spotlight-V100", ".Trashes")]
        for f in fs:
            p = Path(d) / f
            if f.startswith("._") or f == ".metadata_never_index":
                continue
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


HOLD_RE = re.compile(r"^\.\d+\.[0-9a-f]{16}\.hold$")
TMP_RE = re.compile(r"^\.\d+\.[0-9a-f]{16}\.tmp$")
REAL_REPLACE = os.replace


def _base(p) -> str:
    return os.path.basename(os.fspath(p))


def _host_save(dst: Path, rel: str, text: str) -> None:
    """A host atomic save: write a temp file, rename it onto the target."""
    tmp = (dst / rel).parent / f"host-save-{os.urandom(4).hex()}.swp"
    tmp.write_text(text)
    REAL_REPLACE(tmp, dst / rel)


def _no_overlap(report: CopyOutReport | None) -> None:
    if report is not None:
        assert not set(report.applied) & set(report.refused), report


class After:
    """Run ``action`` once, right after the first successful os.link/rename/replace
    whose destination name satisfies ``match(dst_name, src_name)``."""

    def __init__(self, mp: pytest.MonkeyPatch, match, action, fail_next=None) -> None:
        self.fired = False
        self.match, self.action, self.fail_next = match, action, fail_next
        for fn in ("link", "rename", "replace"):
            self._wrap(mp, fn)

    def _wrap(self, mp: pytest.MonkeyPatch, fn: str) -> None:
        real = getattr(os, fn)

        def wrapper(src, dstp, *a, **k):
            if self.fired and self.fail_next and self.fail_next(_base(dstp), _base(src)):
                raise OSError(5, "injected after host save")
            out = real(src, dstp, *a, **k)
            if not self.fired and self.match(_base(dstp), _base(src)):
                self.fired = True
                self.action()
            return out

        mp.setattr(os, fn, wrapper)


# ---- (1) N9-1: host atomic save between the hold and the removal of the name ----

@pytest.mark.parametrize("op", ["modify", "delete"])
def test_host_atomic_save_during_hold_survives_and_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, op: str
) -> None:
    staged, dst, base = _make(tmp_path, {"a.py": "v1\n", "b.py": "b\n"})
    if op == "modify":
        (staged / "a.py").write_text("worker\n")
    else:
        (staged / "a.py").unlink()
    hook = After(
        monkeypatch,
        lambda d, s: HOLD_RE.match(d) is not None,
        lambda: _host_save(dst, "a.py", "host\n"),
    )
    report = _run(staged, dst, base, allowed_write_paths=["**"])
    monkeypatch.undo()
    assert hook.fired
    files = _files(dst)
    assert files.get("a.py") == "host\n", (files, report)
    assert files.get("b.py") == "b\n"
    assert report is not None and "a.py" in report.refused, report
    assert "a.py" not in report.applied
    _no_overlap(report)


# ---- (2) N9-2: host replaces the target right after our commit ----

def _commit_match(name: str):
    return lambda d, s: d == name and TMP_RE.match(s) is not None


@pytest.mark.parametrize("kind", ["new", "modify"])
@pytest.mark.parametrize("then_fail", [False, True])
def test_host_replace_after_commit_is_not_clobbered_or_deleted(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, kind: str, then_fail: bool
) -> None:
    staged, dst, base = _make(tmp_path, {"a.py": "v1\n", "b.py": "b\n"})
    rel = "a.py" if kind == "modify" else "new.py"
    (staged / rel).write_text("worker\n")
    hook = After(
        monkeypatch,
        _commit_match(rel),
        lambda: _host_save(dst, rel, "host\n"),
        fail_next=(lambda d, s: d == rel) if then_fail else None,
    )
    report = _run(staged, dst, base, allowed_write_paths=["**"])
    monkeypatch.undo()
    assert hook.fired
    files = _files(dst)
    assert files.get(rel) == "host\n", (files, report)
    assert files.get("b.py") == "b\n"
    _no_overlap(report)
    assert not [n for n in _hidden_leftovers(dst, set()) if TMP_RE.match(os.path.basename(n))]


# ---- (3) R7-1: failed put-back is visible in the same run ----

def test_failed_put_back_keeps_host_data_visible_and_reports_leftover(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    staged, dst, base = _make(tmp_path, {"a.py": "orig\n"})
    (dst / "a.py").write_text("host edit\n")
    (staged / "a.py").write_text("worker\n")
    state = {"fired": False}
    for fn in ("link", "rename", "replace"):
        real = getattr(os, fn)

        def wrapper(src, dstp, *a, _real=real, **k):
            if _base(dstp) == "a.py" and HOLD_RE.match(_base(src)):
                state["fired"] = True
                raise OSError(1, "injected put-back failure")
            return _real(src, dstp, *a, **k)

        monkeypatch.setattr(os, fn, wrapper)
    report = _run(staged, dst, base, allowed_write_paths=["**"])
    monkeypatch.undo()
    assert state["fired"]
    assert "host edit\n" in _files(dst).values(), _files(dst)
    assert report is not None and "a.py" in report.refused, report
    assert "a.py" not in report.applied
    holds = [p for p in report.leftovers if HOLD_RE.match(os.path.basename(p))]
    assert holds, report
    assert any((dst / p).read_text() == "host edit\n" for p in holds), (holds, _files(dst))


# ---- (4) R7-4: copy_in does not stage our own hold/tmp names ----

def test_copy_in_excludes_our_hold_and_tmp_names(tmp_path: Path) -> None:
    src, staged = tmp_path / "src", tmp_path / "staged"
    src.mkdir()
    staged.mkdir()
    ours = [
        ".4242.0123456789abcdef.hold",
        ".4242.0123456789abcdef.tmp",
        "pkg/.4242.0123456789abcdef.hold",
        "pkg/.4242.0123456789abcdef.tmp",
    ]
    others = ["a.py", "pkg/b.py", ".cache.tmp", ".4242.abc.hold", "x.hold"]
    for rel in (*ours, *others):
        (src / rel).parent.mkdir(parents=True, exist_ok=True)
        (src / rel).write_text("data " + rel + "\n")
    git_init_repo(src)
    git_add_all(src)
    base = copy_in(src, staged)
    staged_files = _files(staged)
    for rel in ours:
        assert rel not in staged_files, staged_files
        assert rel not in base.entries
    for rel in others:
        assert staged_files.get(rel) == "data " + rel + "\n", (rel, staged_files)


# ---- (5) R7-3: a hold works on a volume without hard links ----

@pytest.fixture
def fat_volume(tmp_path: Path) -> Iterator[Path]:
    if sys.platform != "darwin":
        pytest.skip("needs hdiutil")
    image = tmp_path / "fat.sparseimage"
    mount = tmp_path / "fatmnt"
    mount.mkdir()
    made = subprocess.run(
        ["hdiutil", "create", "-size", "20m", "-fs", "MS-DOS", "-volname", "FATR10",
         "-type", "SPARSE", str(image)],
        capture_output=True,
    )
    if made.returncode != 0:
        pytest.skip("cannot create msdos image")
    attached = subprocess.run(
        ["hdiutil", "attach", str(image), "-mountpoint", str(mount)], capture_output=True
    )
    if attached.returncode != 0:
        pytest.skip("cannot attach msdos image")
    try:
        probe = mount / "p1"
        probe.write_text("x")
        try:
            os.link(probe, mount / "p2")
        except OSError:
            pass
        else:
            pytest.skip("volume supports hard links")
        finally:
            for n in ("p1", "p2"):
                if (mount / n).exists():
                    (mount / n).unlink()
        yield mount
    finally:
        subprocess.run(["hdiutil", "detach", str(mount), "-force"], capture_output=True)


def test_edit_delete_and_new_file_work_without_hard_links(
    fat_volume: Path, tmp_path: Path
) -> None:
    # dst and src on the FAT volume; the staged tree stays on the temp (APFS) volume.
    staged, dst, base = _make(
        fat_volume, {"a.py": "a\n", "gone.py": "g\n", "keep.py": "k\n"}, tmp_path
    )
    (staged / "a.py").write_text("a2\n")
    (staged / "gone.py").unlink()
    (staged / "new.py").write_text("n\n")
    report = _run(staged, dst, base, allowed_write_paths=["**"])
    assert _files(dst) == {"a.py": "a2\n", "keep.py": "k\n", "new.py": "n\n"}, (
        _files(dst), report)
    assert report is not None and report.refused == {}, report
    assert sorted(report.applied) == ["a.py", "gone.py", "new.py"]
    # TCR-P1a-r10: macOS writes AppleDouble ._X sidecars on FAT; ignore exactly those.
    leftovers = _hidden_leftovers(dst, set())
    apple_double = {
        n for n in leftovers
        if Path(n).name.startswith("._")
        and len(Path(n).name) > 2
        and (dst / Path(n).parent / Path(n).name[2:]).is_file()
    }
    assert sorted(set(leftovers) - apple_double) == []
    assert apple_double == {
        str(Path(rel).parent / ("._" + Path(rel).name)) for rel in _files(dst)
    }
    for n in apple_double:
        assert (dst / n).read_bytes()[:4] == b"\x00\x05\x16\x07", n
