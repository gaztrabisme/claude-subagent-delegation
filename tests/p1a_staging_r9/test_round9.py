"""Round 9: copy_out compares dst with the copy_in baseline before it modifies, renames
or deletes a baseline file; host drift is refused, never overwritten or deleted."""
from __future__ import annotations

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


def _refused_untouched(dst: Path, before: dict[str, str], report, rel: str) -> None:
    assert _files(dst) == before, (_files(dst), report)
    assert report is not None and rel in report.refused, report
    assert rel not in report.applied
    assert _hidden_leftovers(dst, set()) == []


# ---- (1)-(3) host edit after copy_in vs worker modify / delete / fold rename ----

def test_host_edit_then_worker_modify_is_refused(tmp_path: Path) -> None:
    staged, dst, base = _make(tmp_path, {"a.py": "orig\n", "b.py": "b\n"})
    (dst / "a.py").write_text("host edit\n")
    (staged / "a.py").write_text("worker\n")
    before = _files(dst)
    report = _run(staged, dst, base, allowed_write_paths=["**"])
    _refused_untouched(dst, before, report, "a.py")


def test_host_edit_then_worker_delete_is_refused(tmp_path: Path) -> None:
    staged, dst, base = _make(tmp_path, {"a.py": "orig\n", "b.py": "b\n"})
    (dst / "a.py").write_text("host edit\n")
    (staged / "a.py").unlink()
    before = _files(dst)
    report = _run(staged, dst, base, allowed_write_paths=["**"])
    _refused_untouched(dst, before, report, "a.py")


@pytest.mark.parametrize("worker_text", ["orig\n", "worker\n"])
def test_host_edit_then_fold_rename_case_sensitive_is_refused(
    cs_volume: Path, worker_text: str
) -> None:
    staged, dst, base = _make(cs_volume, {"foo.py": "orig\n"})
    (dst / "foo.py").write_text("host edit\n")
    os.rename(staged / "foo.py", staged / "Foo.py")
    (staged / "Foo.py").write_text(worker_text)
    before = _files(dst)
    report = _run(staged, dst, base, allowed_write_paths=["**"])
    assert _files(dst) == before == {"foo.py": "host edit\n"}, (_files(dst), report)
    assert report is not None and "Foo.py" in report.refused, report
    assert "Foo.py" not in report.applied and "foo.py" not in report.applied
    assert _hidden_leftovers(dst, set()) == []


@pytest.mark.parametrize("worker_text", ["orig\n", "worker\n"])
def test_host_edit_then_fold_rename_case_insensitive_is_refused(
    host: Path, worker_text: str
) -> None:
    staged, dst, base = _make(host, {"foo.py": "orig\n"})
    (dst / "foo.py").write_text("host edit\n")
    os.rename(staged / "foo.py", staged / "Foo.py")
    (staged / "Foo.py").write_text(worker_text)
    before = _files(dst)
    report = _run(staged, dst, base, allowed_write_paths=["**"])
    assert _files(dst) == before == {"foo.py": "host edit\n"}, (_files(dst), report)
    assert report is not None and "Foo.py" in report.refused, report
    assert "Foo.py" not in report.applied and "foo.py" not in report.applied
    assert _hidden_leftovers(dst, set()) == []


# ---- (4) host replaced the baseline file with a symlink or a directory ----

@pytest.mark.parametrize("op", ["modify", "delete"])
def test_host_symlink_replacing_baseline_file_is_untouched(
    tmp_path: Path, op: str
) -> None:
    staged, dst, base = _make(tmp_path, {"a.py": "orig\n"})
    outside = tmp_path / "outside.txt"
    outside.write_text("outside\n")
    (dst / "a.py").unlink()
    os.symlink(outside, dst / "a.py")
    if op == "modify":
        (staged / "a.py").write_text("worker\n")
    else:
        (staged / "a.py").unlink()
    report = _run(staged, dst, base, allowed_write_paths=["**"])
    assert os.path.islink(dst / "a.py")
    assert os.readlink(dst / "a.py") == str(outside)
    assert outside.read_text() == "outside\n"
    assert report is not None and "a.py" in report.refused, report
    assert "a.py" not in report.applied
    assert _hidden_leftovers(dst, set()) == []


@pytest.mark.parametrize("op", ["modify", "delete"])
def test_host_dir_replacing_baseline_file_is_untouched(tmp_path: Path, op: str) -> None:
    staged, dst, base = _make(tmp_path, {"a.py": "orig\n"})
    (dst / "a.py").unlink()
    (dst / "a.py").mkdir()
    (dst / "a.py" / "inner.txt").write_text("host\n")
    if op == "modify":
        (staged / "a.py").write_text("worker\n")
    else:
        (staged / "a.py").unlink()
    before = _files(dst)
    report = _run(staged, dst, base, allowed_write_paths=["**"])
    assert _files(dst) == before == {"a.py/inner.txt": "host\n"}, (_files(dst), report)
    assert (dst / "a.py").is_dir()
    assert report is not None and "a.py" in report.refused, report
    assert "a.py" not in report.applied
    assert _hidden_leftovers(dst, set()) == []


# ---- (5) host edit to a file the worker did not touch ----

def test_host_edit_to_untouched_file_is_kept_and_unreported(tmp_path: Path) -> None:
    staged, dst, base = _make(tmp_path, {"a.py": "orig\n", "b.py": "b\n", "c.py": "c\n"})
    (dst / "b.py").write_text("host edit\n")
    (staged / "a.py").write_text("worker\n")
    report = _run(staged, dst, base, allowed_write_paths=["**"])
    assert _files(dst) == {"a.py": "worker\n", "b.py": "host edit\n", "c.py": "c\n"}
    assert report is not None and report.applied == ["a.py"], report
    assert "b.py" not in report.refused and "c.py" not in report.refused
    assert _hidden_leftovers(dst, set()) == []


# ---- (6) drift appearing between the check and the replace (deterministic injection) ----

class Drift:
    """Just before the staging code moves/replaces/unlinks onto ``name``, rewrite the
    dst baseline file as a host would."""

    def __init__(self, mp: pytest.MonkeyPatch, dst: Path, rel: str, text: str) -> None:
        self.fired = False
        self.dst, self.rel, self.text = dst, rel, text
        self.name = rel.split("/")[-1]
        for fn in ("rename", "replace", "link"):
            self._wrap_move(mp, fn)
        self._wrap_unlink(mp)

    def _fire(self) -> None:
        if not self.fired:
            self.fired = True
            (self.dst / self.rel).write_text(self.text)

    def _wrap_move(self, mp: pytest.MonkeyPatch, fn: str) -> None:
        real = getattr(os, fn)

        def wrapper(src, dstp, *a, **k):
            if os.path.basename(os.fspath(dstp)) == self.name:
                self._fire()
            return real(src, dstp, *a, **k)

        mp.setattr(os, fn, wrapper)

    def _wrap_unlink(self, mp: pytest.MonkeyPatch) -> None:
        real = os.unlink

        def wrapper(path, *a, **k):
            if os.path.basename(os.fspath(path)) == self.name:
                self._fire()
            return real(path, *a, **k)

        mp.setattr(os, "unlink", wrapper)


@pytest.mark.parametrize("op", ["modify", "delete"])
def test_drift_between_check_and_apply_keeps_host_content_or_refuses(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, op: str
) -> None:
    staged, dst, base = _make(tmp_path, {"a.py": "orig\n"})
    if op == "modify":
        (staged / "a.py").write_text("worker\n")
    else:
        (staged / "a.py").unlink()
    drift = Drift(monkeypatch, dst, "a.py", "late host edit\n")
    report = _run(staged, dst, base, allowed_write_paths=["**"])
    monkeypatch.undo()
    assert drift.fired
    files = _files(dst)
    kept = files.get("a.py") == "late host edit\n"
    refused = report is not None and "a.py" in report.refused
    assert kept or refused, (files, report)
    if refused:
        assert "a.py" not in report.applied
    assert _hidden_leftovers(dst, set()) == []


# ---- (7) clean run: no false refusals ----

def test_clean_run_applies_everything(tmp_path: Path) -> None:
    staged, dst, base = _make(
        tmp_path, {"a.py": "a\n", "b.py": "b\n", "pkg/c.py": "c\n", "keep.py": "k\n"}
    )
    (staged / "a.py").write_text("a2\n")
    (staged / "b.py").unlink()
    (staged / "pkg" / "c.py").write_text("c2\n")
    (staged / "new.py").write_text("n\n")
    (staged / "pkg" / "d.py").write_text("d\n")
    report = _run(staged, dst, base, allowed_write_paths=["**"])
    assert _files(dst) == {
        "a.py": "a2\n", "pkg/c.py": "c2\n", "keep.py": "k\n",
        "new.py": "n\n", "pkg/d.py": "d\n",
    }
    assert report is not None and report.refused == {}, report
    assert sorted(report.applied) == ["a.py", "b.py", "new.py", "pkg/c.py", "pkg/d.py"]
    assert _hidden_leftovers(dst, set()) == []


def test_clean_fold_rename_still_applies(host: Path) -> None:
    staged, dst, base = _make(host, {"foo.py": "orig\n"})
    os.rename(staged / "foo.py", staged / "Foo.py")
    (staged / "Foo.py").write_text("new\n")
    report = _run(staged, dst, base, allowed_write_paths=["**"])
    assert _files(dst) == {"Foo.py": "new\n"}
    assert report is not None and report.refused == {}, report
    assert "Foo.py" in report.applied


def test_clean_fold_rename_case_sensitive_still_applies(cs_volume: Path) -> None:
    staged, dst, base = _make(cs_volume, {"foo.py": "orig\n"})
    os.rename(staged / "foo.py", staged / "Foo.py")
    (staged / "Foo.py").write_text("new\n")
    report = _run(staged, dst, base, allowed_write_paths=["**"])
    assert _files(dst) == {"Foo.py": "new\n"}
    assert report is not None and report.refused == {}, report
