"""Round 12: late in-place write through a pre-opened fd (R8-3); stale files of a hard
stop are reported, not deleted (R9-1); probe names do not outlive a run or get staged
(R9-2); a copy error is not reported as a host change (R9-3). Behaviour only."""
from __future__ import annotations

import errno
import os
import re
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



@pytest.fixture(params=["apfs_forced", "msdos"])
def nolink(request, tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Yield (base_dir, staged_root, undo) for a volume without hard links."""
    if request.param == "apfs_forced":
        def no_link(*a, **k):
            raise OSError(errno.ENOTSUP, "hard links not supported")

        monkeypatch.setattr(os, "link", no_link)
        return tmp_path, None
    fat = request.getfixturevalue("fat_volume")
    return fat, tmp_path


def _setup(nolink, files: dict[str, str]):
    base_dir, staged_root = nolink
    return _make(base_dir, files, staged_root)


def _hold_or_tmp(dst: Path) -> list[str]:
    return sorted(
        p for p in _all_rel(dst)
        if HOLD_RE.match(os.path.basename(p)) or TMP_RE.match(os.path.basename(p))
    )


def _all_rel(dst: Path) -> list[str]:
    out = []
    for d, ds, fs in os.walk(dst):
        ds[:] = [x for x in ds if x not in (".fseventsd", ".Spotlight-V100", ".Trashes")]
        for f in fs:
            if f.startswith("._") or f == ".metadata_never_index":
                continue
            out.append(str((Path(d) / f).relative_to(dst)))
    return out


def _listed(report, rel: str) -> bool:
    names = {os.path.basename(p) for p in report.leftovers} | set(report.leftovers)
    return rel in names or os.path.basename(rel) in names


def _target_write_hook(monkeypatch, dst: Path, rel: str, action, exc: BaseException):
    """On the first os.write into the (new) file at dst/rel: run ``action`` then raise exc."""
    real = os.write
    state = {"fired": False}

    def wrapper(fd, data):
        if not state["fired"]:
            try:
                mine = os.fstat(fd).st_ino == os.stat(dst / rel).st_ino
            except OSError:
                mine = False
            if mine:
                state["fired"] = True
                action()
                raise exc
        return real(fd, data)

    monkeypatch.setattr(os, "write", wrapper)
    return state


def _rel_mod(kind: str) -> str:
    return "a.py" if kind == "modify" else "new.py"


@pytest.fixture(params=["apfs", "apfs_forced", "msdos"])
def vol(request, tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    if request.param == "apfs":
        return tmp_path, None
    if request.param == "apfs_forced":
        def no_link(*a, **k):
            raise OSError(errno.ENOTSUP, "hard links not supported")

        monkeypatch.setattr(os, "link", no_link)
        return tmp_path, None
    return request.getfixturevalue("fat_volume"), tmp_path


# ---- (1) R8-3: late in-place write through a pre-opened fd ----

LATE = b"LATE-APPEND\n"


def _visible_contents(dst: Path, report) -> list[bytes]:
    listed = set()
    if report is not None:
        listed = {os.path.basename(p) for p in report.leftovers} | set(report.leftovers)
    out = []
    for rel in _all_rel(dst):
        name = os.path.basename(rel)
        if HOLD_RE.match(name) and name not in listed and rel not in listed:
            continue
        out.append((dst / rel).read_bytes())
    return out


@pytest.mark.parametrize("op", ["modify", "delete"])
def test_late_in_place_write_is_kept_and_reported(
    vol, monkeypatch: pytest.MonkeyPatch, op: str
) -> None:
    staged, dst, base = _setup(vol, {"a.py": "orig\n", "b.py": "b\n"})
    if op == "modify":
        (staged / "a.py").write_text("worker\n")
    else:
        (staged / "a.py").unlink()
    host_fd = os.open(dst / "a.py", os.O_WRONLY | os.O_APPEND)
    ino = os.fstat(host_fd).st_ino
    real_read, real_write = os.read, os.write
    state = {"fired": False}

    def reader(fd, n):
        data = real_read(fd, n)
        if data == b"" and not state["fired"] and fd != host_fd:
            try:
                same = os.fstat(fd).st_ino == ino
            except OSError:
                same = False
            if same:
                state["fired"] = True
                real_write(host_fd, LATE)  # after the hash, before the hold goes
        return data

    monkeypatch.setattr(os, "read", reader)
    try:
        report = _run(staged, dst, base, allowed_write_paths=["**"])
    finally:
        monkeypatch.undo()
        os.close(host_fd)
    assert state["fired"]
    assert report is not None, "copy_out should report, not raise"
    assert any(LATE in c for c in _visible_contents(dst, report)), (_files_safe(dst), report)
    assert "a.py" in report.refused or report.leftovers, report
    assert _files_safe(dst).get("b.py") == "b\n"


def _files_safe(dst: Path) -> dict[str, str]:
    return {p: (dst / p).read_bytes().decode("utf-8", "replace") for p in _all_rel(dst)}


# ---- (2) R9-1: leftovers of a hard stop mid fallback copy ----

STALE_TMP = ".4242.0123456789abcdef.tmp"


def test_truncated_file_from_a_killed_run_is_reported_and_kept(nolink) -> None:
    """The truncated file at the final name is neither deleted nor overwritten and is
    named in report.leftovers (the chosen reporting channel). The stale .tmp may be
    swept (r8); nothing is asserted about it."""
    staged, dst, base = _setup(nolink, {"keep.py": "k\n"})
    (staged / "new.py").write_text("worker content\n")
    (dst / "new.py").write_text("wor")  # truncated by the kill
    (dst / STALE_TMP).write_text("worker content\n")
    report = _run(staged, dst, base, allowed_write_paths=["**"])
    files = _files_safe(dst)
    assert report is not None, "copy_out should report, not raise"
    assert "new.py" not in report.applied, report
    assert files.get("new.py") == "wor", files  # not deleted, not overwritten
    assert "new.py" in report.leftovers, ("truncated file not in leftovers", report)
    assert files.get("keep.py") == "k\n"


# ---- (3) R9-2: probe names ----

_OWN_SHAPE = re.compile(r"^\.\d+\.[0-9a-f]{16}\.[a-z]+$")


def test_no_probe_leftovers_after_a_run(nolink) -> None:
    staged, dst, base = _setup(nolink, {"a.py": "a\n"})
    (staged / "a.py").write_text("a2\n")
    (staged / "new.py").write_text("n\n")
    report = _run(staged, dst, base, allowed_write_paths=["**"])
    assert report is not None and report.refused == {}, report
    assert not [p for p in _all_rel(dst) if "linkprobe" in p or "probe" in p.lower()]
    assert not [p for p in _all_rel(dst) if _OWN_SHAPE.match(os.path.basename(p))]


def test_probe_left_by_a_failed_unlink_is_not_staged_by_copy_in(
    nolink, monkeypatch: pytest.MonkeyPatch
) -> None:
    staged, dst, base = _setup(nolink, {"a.py": "a\n"})
    (staged / "new.py").write_text("n\n")
    real = os.unlink
    probe_shape = re.compile(r"^\.\d+\.[0-9a-f]{16}\.(linkprobe|probe)$")

    def unlink(path, *a, **k):
        if probe_shape.match(os.path.basename(os.fspath(path))):
            raise OSError(5, "injected unlink failure")
        return real(path, *a, **k)

    monkeypatch.setattr(os, "unlink", unlink)
    _run(staged, dst, base, allowed_write_paths=["**"])
    monkeypatch.undo()
    again = dst.parent / "staged_again"
    again.mkdir()
    copy_in(dst, again, tracked_only=False)
    assert not [p for p in _all_rel(again) if _OWN_SHAPE.match(os.path.basename(p))]


# ---- (4) R9-3: a copy error is not reported as a host change ----

def test_copy_error_on_edit_is_not_reported_as_changed_on_host(
    nolink, monkeypatch: pytest.MonkeyPatch
) -> None:
    staged, dst, base = _setup(nolink, {"a.py": "v1\n", "b.py": "b\n"})
    (staged / "a.py").write_text("worker content\n")
    state = _target_write_hook(monkeypatch, dst, "a.py", lambda: None, OSError(5, "injected"))
    report = _run(staged, dst, base, allowed_write_paths=["**"])
    monkeypatch.undo()
    assert state["fired"]
    assert report is not None and "a.py" in report.refused, report
    assert "changed on host" not in report.refused["a.py"], report.refused
    assert "v1\n" in _files_safe(dst).values()
