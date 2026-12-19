"""Round 8: (1) a host file that appears after copy_out's existence check and before
the write/rename is never overwritten; (2) stale hidden temp files of ours are swept at
the start of copy_out, nothing else is; (3) a path is never both applied and refused.
Behaviour only: any atomic no-replace mechanism (link+unlink, renameat2, ...) passes.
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


class Race:
    """Create a host file at ``dst/rel`` the first time the staging code either sees
    that name missing (os.stat/os.lstat) or is about to rename/replace/link onto it."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch, dst: Path, rel: str, text: str):
        self.fired = False
        self.dst, self.rel, self.text = dst, rel, text
        self.name = rel.split("/")[-1]
        for fn in ("stat", "lstat"):
            self._wrap_stat(monkeypatch, fn)
        for fn in ("rename", "replace", "link"):
            self._wrap_move(monkeypatch, fn)

    def _fire(self) -> None:
        if not self.fired:
            self.fired = True
            (self.dst / self.rel).write_text(self.text)

    def _wrap_stat(self, mp: pytest.MonkeyPatch, fn: str) -> None:
        real = getattr(os, fn)

        def wrapper(path, *a, **k):
            try:
                return real(path, *a, **k)
            except FileNotFoundError:
                if os.path.basename(os.fspath(path)) == self.name:
                    self._fire()
                raise

        mp.setattr(os, fn, wrapper)

    def _wrap_move(self, mp: pytest.MonkeyPatch, fn: str) -> None:
        real = getattr(os, fn)

        def wrapper(src, dstp, *a, **k):
            if os.path.basename(os.fspath(dstp)) == self.name:
                self._fire()
            return real(src, dstp, *a, **k)

        mp.setattr(os, fn, wrapper)


def test_race_fold_rename_target_appears_is_not_clobbered(
    cs_volume: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    staged, dst, base = _make(cs_volume, {"foo.py": "old\n"})
    os.rename(staged / "foo.py", staged / "Foo.py")
    (staged / "Foo.py").write_text("new\n")
    race = Race(monkeypatch, dst, "Foo.py", "host\n")
    report = _run(staged, dst, base, allowed_write_paths=["**"])
    monkeypatch.undo()
    assert race.fired
    assert _files(dst) == {"foo.py": "old\n", "Foo.py": "host\n"}, (_files(dst), report)
    assert report is not None and "Foo.py" in report.refused, report
    assert "Foo.py" not in report.applied and "foo.py" not in report.applied
    assert _hidden_leftovers(dst, set()) == []


def test_race_plain_new_file_target_appears_is_not_clobbered(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    staged, dst, base = _make(tmp_path, {"keep.py": "k\n"})
    (staged / "new.py").write_text("worker\n")
    race = Race(monkeypatch, dst, "new.py", "host\n")
    report = _run(staged, dst, base, allowed_write_paths=["**"])
    monkeypatch.undo()
    assert race.fired
    assert _files(dst) == {"keep.py": "k\n", "new.py": "host\n"}, (_files(dst), report)
    assert report is not None and "new.py" in report.refused, report
    assert "new.py" not in report.applied
    assert _hidden_leftovers(dst, set()) == []


def test_race_new_file_in_new_subdir_target_appears(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    staged, dst, base = _make(tmp_path, {"keep.py": "k\n"})
    (staged / "sub").mkdir()
    (staged / "sub" / "n.py").write_text("worker\n")
    # the host creates sub/n.py after the check; its parent must exist for that
    (dst / "sub").mkdir()
    race = Race(monkeypatch, dst, "sub/n.py", "host\n")
    report = _run(staged, dst, base, allowed_write_paths=["**"])
    monkeypatch.undo()
    assert race.fired
    assert _files(dst)["sub/n.py"] == "host\n", (_files(dst), report)
    assert report is not None and "sub/n.py" in report.refused
    assert _hidden_leftovers(dst, set()) == []


# ---- (2) stale temp sweep ----

STALE = ".4242.0123456789abcdef.tmp"
SURVIVORS = [
    ".env.tmp",
    ".cache.tmp",
    ".4242.tmp",
    ".4242.abc.tmp",  # hex part too short
    ".x.0123456789abcdef.tmp",  # pid part not numeric
    ".4242.0123456789abcdeg.tmp",  # not hex
    "4242.0123456789abcdef.tmp",  # not hidden
    ".4242.0123456789abcdef.tmp.keep",
]


def test_stale_temp_of_ours_is_swept_user_files_survive(tmp_path: Path) -> None:
    staged, dst, base = _make(tmp_path, {"a.py": "a\n", "pkg/b.py": "b\n"})
    for d in (dst, dst / "pkg"):
        (d / STALE).write_text("stale\n")
        for name in SURVIVORS:
            (d / name).write_text("user " + name + "\n")
    (staged / "a.py").write_text("a2\n")
    (staged / "pkg" / "b.py").write_text("b2\n")
    report = _run(staged, dst, base, allowed_write_paths=["**"])
    assert report is not None and sorted(report.applied) == ["a.py", "pkg/b.py"], report
    files = _files(dst)
    for d in ("", "pkg/"):
        assert d + STALE not in files, files
        for name in SURVIVORS:
            assert files.get(d + name) == "user " + name + "\n", (d + name, files)


def test_stale_temp_swept_in_directory_of_new_file(tmp_path: Path) -> None:
    staged, dst, base = _make(tmp_path, {"keep.py": "k\n"})
    (dst / "newdir").mkdir()
    (dst / "newdir" / STALE).write_text("stale\n")
    (dst / "newdir" / ".env.tmp").write_text("user\n")
    (staged / "newdir").mkdir()
    (staged / "newdir" / "n.py").write_text("n\n")
    report = _run(staged, dst, base, allowed_write_paths=["**"])
    assert report is not None and "newdir/n.py" in report.applied, report
    files = _files(dst)
    assert "newdir/" + STALE not in files, files
    assert files["newdir/.env.tmp"] == "user\n"


# ---- (3) report consistency across the r6/r7 injection scenarios ----

def _consistent(report: CopyOutReport | None) -> None:
    if report is not None:
        both = set(report.applied) & set(report.refused)
        assert not both, (both, report)
        assert len(report.applied) == len(set(report.applied)), report


def _sc_pair(cs: Path, host_: Path):
    staged, dst, base = _make(cs, {"foo.py": "old1\n", "Foo.py": "old2\n"})
    (staged / "foo.py").unlink()
    (staged / "Foo.py").write_text("new2\n")
    return staged, dst, base


def _sc_cs_rename(cs: Path, host_: Path):
    staged, dst, base = _make(cs, {"foo.py": "old\n"})
    os.rename(staged / "foo.py", staged / "Foo.py")
    (staged / "Foo.py").write_text("new\n")
    return staged, dst, base


def _sc_host_rename(cs: Path, host_: Path):
    staged, dst, base = _make(host_, {"foo.py": "old\n"})
    os.rename(staged / "foo.py", staged / "Foo.py")
    (staged / "Foo.py").write_text("new\n")
    return staged, dst, base


def _sc_cross_dir(cs: Path, host_: Path):
    staged, dst, base = _make(host_, {"A/foo.py": "old\n"}, cs)
    (staged / "a").mkdir()
    os.rename(staged / "A" / "foo.py", staged / "a" / "foo.py")
    os.rmdir(staged / "A")
    (staged / "a" / "foo.py").write_text("new\n")
    return staged, dst, base


def _sc_dir_to_file(cs: Path, host_: Path):
    staged, dst, base = _make(host_, {"config/s.py": "s\n", "config/.env": "E\n"})
    os.unlink(staged / "config" / "s.py")
    os.rmdir(staged / "config")
    (staged / "config").write_text("file\n")
    return staged, dst, base


def _sc_host_added(cs: Path, host_: Path):
    staged, dst, base = _make(cs, {"foo.py": "old\n"})
    (dst / "Foo.py").write_text("host\n")
    os.rename(staged / "foo.py", staged / "Foo.py")
    (staged / "Foo.py").write_text("new\n")
    return staged, dst, base


@pytest.mark.parametrize("scenario", [_sc_pair, _sc_cs_rename, _sc_host_rename,
                                      _sc_cross_dir, _sc_dir_to_file, _sc_host_added])
@pytest.mark.parametrize("fn,nth,exc", [
    (None, 0, None),
    ("replace", 1, OSError(5, "injected")),
    ("replace", 2, OSError(5, "injected")),
    ("rename", 1, OSError(5, "injected")),
    ("rename", 2, OSError(5, "injected")),
    ("replace", 1, KeyboardInterrupt()),
])
def test_report_never_lists_a_path_as_applied_and_refused(
    tmp_path: Path, cs_volume: Path, scenario, fn, nth, exc,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    if scenario not in (_sc_pair, _sc_cs_rename, _sc_host_added) and not _fs_insensitive(
        tmp_path
    ):
        pytest.skip("temp filesystem is case-sensitive")
    cs, host_ = cs_volume, tmp_path
    staged, dst, base = scenario(cs, host_)
    if fn is not None:
        _inject(monkeypatch, fn, nth, exc)
    report = None
    with contextlib.suppress(StagingError, KeyboardInterrupt):
        report = copy_out(staged, dst, base, allowed_write_paths=["**"])
    monkeypatch.undo()
    _consistent(report)
