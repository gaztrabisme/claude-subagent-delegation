"""Round 11 (N10-1): on a volume without hard links the fallback never unlinks the
target by name after a failure; a host atomic save onto the target survives an error
or interrupt during the copy; partial worker files are absent or listed in
report.leftovers; successful fallbacks still apply; the put-back keeps the host file
visible. The no-hard-link case is forced on APFS by making os.link raise ENOTSUP and
checked on a real msdos image too."""
from __future__ import annotations

import contextlib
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


# ---- (1) host atomic save during the copy, then an error or interrupt ----

@pytest.mark.parametrize("kind", ["new", "modify"])
@pytest.mark.parametrize("exc_factory", [lambda: OSError(5, "injected"), KeyboardInterrupt],
                         ids=["oserror", "keyboardinterrupt"])
def test_host_save_during_fallback_copy_survives_failure(
    nolink, monkeypatch: pytest.MonkeyPatch, kind: str, exc_factory
) -> None:
    staged, dst, base = _setup(nolink, {"a.py": "v1\n", "b.py": "b\n"})
    rel = _rel_mod(kind)
    (staged / rel).write_text("worker content\n")
    state = _target_write_hook(
        monkeypatch, dst, rel, lambda: _host_save(dst, rel, "host\n"), exc_factory()
    )
    report = None
    with contextlib.suppress(StagingError, KeyboardInterrupt):
        report = copy_out(staged, dst, base, allowed_write_paths=["**"])
    monkeypatch.undo()
    assert state["fired"]
    files = _files(dst)
    assert files.get(rel) == "host\n", (files, report)
    assert files.get("b.py") == "b\n"
    if report is not None:
        assert rel in report.refused and rel not in report.applied, report
        assert not set(report.applied) & set(report.refused)
        for p in _hold_or_tmp(dst):
            assert _listed(report, p), (p, report)


# ---- (2) error mid-copy, no host change ----

@pytest.mark.parametrize("kind", ["new", "modify"])
def test_error_mid_copy_leaves_no_silent_partial_file(
    nolink, monkeypatch: pytest.MonkeyPatch, kind: str
) -> None:
    staged, dst, base = _setup(nolink, {"a.py": "v1\n", "b.py": "b\n"})
    rel = _rel_mod(kind)
    (staged / rel).write_text("worker content\n")
    state = _target_write_hook(monkeypatch, dst, rel, lambda: None, OSError(5, "injected"))
    report = _run(staged, dst, base, allowed_write_paths=["**"])
    monkeypatch.undo()
    assert state["fired"]
    assert report is not None and rel in report.refused, report
    assert rel not in report.applied
    files = _files(dst)
    assert files.get("b.py") == "b\n"
    if rel in files:
        assert _listed(report, rel), ("partial file present but not listed", files, report)
        assert files[rel] != "v1\n" or kind == "modify"
    for p in _hold_or_tmp(dst):
        assert _listed(report, p), (p, files, report)
    if kind == "modify":
        # the baseline content is not lost: at its name or in a listed leftover
        assert "v1\n" in files.values(), files


# ---- (3) a fallback that succeeds still applies ----

def test_fallback_success_applies_everything(nolink) -> None:
    staged, dst, base = _setup(nolink, {"a.py": "a\n", "gone.py": "g\n", "keep.py": "k\n"})
    (staged / "a.py").write_text("a2\n")
    (staged / "gone.py").unlink()
    (staged / "new.py").write_text("n\n")
    (staged / "sub").mkdir()
    (staged / "sub" / "n2.py").write_text("n2\n")
    report = _run(staged, dst, base, allowed_write_paths=["**"])
    assert _files(dst) == {"a.py": "a2\n", "keep.py": "k\n", "new.py": "n\n",
                           "sub/n2.py": "n2\n"}, (_files(dst), report)
    assert report is not None and report.refused == {}, report
    assert sorted(report.applied) == ["a.py", "gone.py", "new.py", "sub/n2.py"]
    assert _hold_or_tmp(dst) == []


# ---- (4) put-back without hard links keeps the host file visible ----

@pytest.mark.parametrize("op", ["modify", "delete"])
def test_put_back_without_hard_links_keeps_host_file_visible(nolink, op: str) -> None:
    staged, dst, base = _setup(nolink, {"a.py": "orig\n", "b.py": "b\n"})
    (dst / "a.py").write_text("host edit\n")
    if op == "modify":
        (staged / "a.py").write_text("worker\n")
    else:
        (staged / "a.py").unlink()
    report = _run(staged, dst, base, allowed_write_paths=["**"])
    assert report is not None and "a.py" in report.refused, report
    assert "a.py" not in report.applied
    files = _files(dst)
    assert files.get("b.py") == "b\n"
    visible = [p for p, c in files.items()
               if c == "host edit\n" and not HOLD_RE.match(os.path.basename(p))]
    assert visible, ("host file only under a hold name or missing", files, report)
    for p in _hold_or_tmp(dst):
        assert _listed(report, p), (p, report)
