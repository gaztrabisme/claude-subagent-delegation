"""Round 6: reviewer repros R3-1 / N5-1 (design A).

Pinned behaviour: copy_out never deletes anything recursively or unchecked. A write
onto an existing dst directory, a write with a pending delete beneath it, or a write
beneath a baseline file is refused (in report.refused); deletes beneath a refused
path are held back; a fold group with more than one delete is refused whole; an
interrupted fold rename leaves exactly one complete file and no hidden leftovers
(at most one hidden ``*.tmp`` file is tolerated for BaseException; none otherwise).
"""
from __future__ import annotations

import contextlib
import os
import subprocess
import sys
import unicodedata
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
         "-volname", "csr6", "-type", "SPARSE", str(image)],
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


def _fold(rel: str) -> str:
    return unicodedata.normalize("NFC", rel).casefold()


def _run(staged: Path, dst: Path, base, **kw) -> CopyOutReport | None:
    try:
        return copy_out(staged, dst, base, **kw)
    except StagingError:
        return None


def _hidden_leftovers(dst: Path, names_before: set[str]) -> list[str]:
    """Entries that were not in dst before and look like backup/temp debris."""
    out = []
    for d, ns, fs in os.walk(dst):
        for n in (*ns, *fs):
            if n in names_before:
                continue
            if n.startswith(".") or n.endswith((".bak", ".old", ".tmp")):
                out.append(str((Path(d) / n).relative_to(dst)))
    return sorted(out)


def _assert_no_unapplied_loss(
    before: dict[str, str], dst: Path, report: CopyOutReport | None
) -> None:
    """Property: an original file may vanish only if its delete is reported applied
    (a fold-renamed file may reappear under a fold-equal name)."""
    after = _files(dst)
    after_folded = {_fold(p) for p in after}
    for rel in before:
        if rel in after:
            continue
        applied = report is not None and rel in report.applied
        survived_as_fold = _fold(rel) in after_folded
        assert applied or survived_as_fold, (
            f"{rel!r} vanished without being reported applied",
            report,
            after,
        )


def _turn_dir_into_file(staged: Path, dirrel: str) -> None:
    root = staged / dirrel
    for d, ns, fs in os.walk(root, topdown=False):
        for f in fs:
            os.unlink(Path(d) / f)
        for n in ns:
            os.rmdir(Path(d) / n)
    os.rmdir(root)
    root.write_text("now a file\n")


# ---------------- 1. R3-1 / N5-1: directory turned into a file ----------------

_CONFIG_FILES = {
    "config/settings.py": "settings\n",
    "config/.env": "SECRET=1\n",
    "config/credentials.json": '{"k": 1}\n',
}


def _assert_config_intact(
    dst: Path, before: dict[str, str], report, dirs_before: set[str]
) -> None:
    after = _files(dst)
    for rel, text in before.items():
        assert after.get(rel) == text, (rel, after, report)
    assert (dst / "config").is_dir()
    assert report is not None, "copy_out should refuse, not raise"
    assert "config" in report.refused, report
    assert "config" not in report.applied
    assert _files(dst) == before  # TCR-P1a-r6 v2
    assert _dirs(dst) == dirs_before
    assert not any(q.is_symlink() for q in dst.rglob("*"))


def test_dir_to_file_keeps_excluded_and_tracked_files(tmp_path: Path) -> None:
    staged, dst, base = _make(tmp_path, _CONFIG_FILES)
    assert not (staged / "config" / ".env").exists()  # excluded from staging
    _turn_dir_into_file(staged, "config")
    before = _files(dst)
    dirs_before = _dirs(dst)
    report = _run(staged, dst, base, allowed_write_paths=["**"])
    _assert_config_intact(dst, before, report, dirs_before)
    _assert_no_unapplied_loss(before, dst, report)


def test_dir_to_file_keeps_host_added_file(tmp_path: Path) -> None:
    staged, dst, base = _make(tmp_path, _CONFIG_FILES)
    (dst / "config" / "host_added.txt").write_text("added after copy_in\n")
    _turn_dir_into_file(staged, "config")
    before = _files(dst)
    dirs_before = _dirs(dst)
    report = _run(staged, dst, base, allowed_write_paths=["**"])
    _assert_config_intact(dst, before, report, dirs_before)
    assert (dst / "config" / "host_added.txt").read_text() == "added after copy_in\n"
    _assert_no_unapplied_loss(before, dst, report)


def test_dir_to_file_when_deletes_are_refused_by_allowlist(tmp_path: Path) -> None:
    files = {k.replace("config/", "src/config/"): v for k, v in _CONFIG_FILES.items()}
    staged, dst, base = _make(tmp_path, files)
    _turn_dir_into_file(staged, "src/config")
    before = _files(dst)
    dirs_before = _dirs(dst)
    # "src/*" allows the write of src/config but not the deletes beneath it.
    report = _run(staged, dst, base, allowed_write_paths=["src/*"])
    after = _files(dst)
    for rel, text in before.items():
        assert after.get(rel) == text, (rel, after, report)
    assert (dst / "src" / "config").is_dir()
    assert report is not None
    assert "src/config" in report.refused, report
    assert "src/config" not in report.applied
    assert after == before  # TCR-P1a-r6 v2
    assert _dirs(dst) == dirs_before
    assert not any(q.is_symlink() for q in dst.rglob("*"))
    _assert_no_unapplied_loss(before, dst, report)


def test_write_with_pending_delete_beneath_is_refused_and_delete_held(
    tmp_path: Path,
) -> None:
    staged, dst, base = _make(tmp_path, {"d/x.py": "x\n", "d/y.py": "y\n"})
    _turn_dir_into_file(staged, "d")
    before = _files(dst)
    report = _run(staged, dst, base, allowed_write_paths=["**"])
    assert _files(dst) == before
    assert report is not None and "d" in report.refused
    assert "d/x.py" not in report.applied and "d/y.py" not in report.applied
    assert _hidden_leftovers(dst, set()) == []


def test_write_beneath_baseline_file_is_refused(tmp_path: Path) -> None:
    staged, dst, base = _make(tmp_path, {"a": "payload\n"})
    (staged / "a").unlink()
    (staged / "a").mkdir()
    (staged / "a" / "b").write_text("nested\n")
    before = _files(dst)
    report = _run(staged, dst, base, allowed_write_paths=["**"])
    assert report is not None and "a/b" in report.refused, report
    assert "a/b" not in report.applied
    assert not (dst / "a" / "b").exists()
    assert _hidden_leftovers(dst, set()) == []
    _assert_no_unapplied_loss(before, dst, report)


def test_case_variant_file_over_baseline_dir_keeps_dir_contents(
    host: Path, cs_volume: Path
) -> None:
    # dst (APFS, case-insensitive) holds sub/keep.py; staged (case-sensitive) adds a
    # file "Sub" which on dst would land on the existing directory "sub".
    staged, dst, base = _make(host, {"sub/keep.py": "keep\n"}, cs_volume)
    (staged / "Sub").write_text("file named Sub\n")
    before = _files(dst)
    report = _run(staged, dst, base, allowed_write_paths=["**"])
    assert _files(dst) == before
    assert (dst / "sub").is_dir()
    assert report is not None and "Sub" in report.refused, report
    assert _hidden_leftovers(dst, set()) == []
    _assert_no_unapplied_loss(before, dst, report)


def test_case_variant_file_beside_deleted_dir_content_keeps_keep_py(
    host: Path, cs_volume: Path
) -> None:
    staged, dst, base = _make(host, {"sub/keep.py": "keep\n"}, cs_volume)
    os.unlink(staged / "sub" / "keep.py")
    os.rmdir(staged / "sub")
    (staged / "Sub").write_text("file named Sub\n")
    before = _files(dst)
    report = _run(staged, dst, base, allowed_write_paths=["**"])
    assert _files(dst).get("sub/keep.py") == "keep\n", (_files(dst), report)
    assert report is not None and "Sub" in report.refused, report
    assert "sub/keep.py" not in report.applied
    assert _hidden_leftovers(dst, set()) == []
    _assert_no_unapplied_loss(before, dst, report)


def test_fold_group_with_two_deletes_is_refused_whole(cs_volume: Path) -> None:
    staged, dst, base = _make(cs_volume, {"foo.py": "lower\n", "FOO.py": "upper\n"})
    (staged / "foo.py").unlink()
    (staged / "FOO.py").unlink()
    (staged / "Foo.py").write_text("merged\n")
    before = _files(dst)
    report = _run(staged, dst, base, allowed_write_paths=["**"])
    assert _files(dst) == before, (_files(dst), report)
    assert report is not None
    assert "foo.py" not in report.applied and "FOO.py" not in report.applied
    assert _hidden_leftovers(dst, set()) == []


# ---------------- 2/3. interrupted and failing fold renames ----------------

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


def _rename_setup(host: Path):
    staged, dst, base = _make(host, {"foo.py": "old\n"})
    os.rename(staged / "foo.py", staged / "Foo.py")
    (staged / "Foo.py").write_text("new\n")
    return staged, dst, base


def _assert_one_complete_file(dst: Path, names_before: set[str], allow_tmp: bool) -> None:
    left = _hidden_leftovers(dst, names_before)
    files = {p: c for p, c in _files(dst).items() if p not in left}
    assert len(files) == 1, (files, left)
    (content,) = files.values()
    assert content in ("old\n", "new\n"), files
    if allow_tmp:
        # At most one hidden *.tmp file may remain after a BaseException.
        assert len(left) <= 1 and all(n.endswith(".tmp") for n in left), left
    else:
        assert left == [], left
    assert not any((dst / p).is_dir() for p in os.listdir(dst))


@pytest.mark.parametrize("fn", ["rename", "replace"])
@pytest.mark.parametrize("nth", [1, 2, 3])
def test_keyboard_interrupt_during_fold_rename(
    host: Path, monkeypatch: pytest.MonkeyPatch, fn: str, nth: int
) -> None:
    staged, dst, base = _rename_setup(host)
    names_before = _all_names(dst)
    before = _files(dst)
    _inject(monkeypatch, fn, nth, KeyboardInterrupt())
    with contextlib.suppress(KeyboardInterrupt):
        copy_out(staged, dst, base, allowed_write_paths=["**"])
    monkeypatch.undo()
    _assert_one_complete_file(dst, names_before, allow_tmp=True)
    _assert_no_unapplied_loss(before, dst, None)


@pytest.mark.parametrize("fn", ["rename", "replace"])
@pytest.mark.parametrize("nth", [1, 2, 3])
def test_oserror_during_fold_rename(
    host: Path, monkeypatch: pytest.MonkeyPatch, fn: str, nth: int
) -> None:
    staged, dst, base = _rename_setup(host)
    names_before = _all_names(dst)
    before = _files(dst)
    _inject(monkeypatch, fn, nth, OSError(5, "injected"))
    report = _run(staged, dst, base, allowed_write_paths=["**"])
    monkeypatch.undo()
    _assert_one_complete_file(dst, names_before, allow_tmp=False)
    _assert_no_unapplied_loss(before, dst, report)


@pytest.mark.parametrize("exc", [KeyboardInterrupt(), OSError(5, "injected")])
def test_interrupt_writing_over_dir_leaves_no_leftover_dirs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, exc: BaseException
) -> None:
    staged, dst, base = _make(tmp_path, _CONFIG_FILES)
    _turn_dir_into_file(staged, "config")
    names_before = _all_names(dst)
    before = _files(dst)
    dirs_before = _dirs(dst)
    for fn in ("rename", "replace"):
        _inject(monkeypatch, fn, 1, exc)
    report = None
    with contextlib.suppress(KeyboardInterrupt, StagingError):
        report = copy_out(staged, dst, base, allowed_write_paths=["**"])
    monkeypatch.undo()
    assert _files(dst) == before
    assert _dirs(dst) == dirs_before
    assert _hidden_leftovers(dst, names_before) == []
    _assert_no_unapplied_loss(before, dst, report)


# ---------------- 4. property over refusal scenarios ----------------

def _scenario_dir_to_file(tmp: Path):
    staged, dst, base = _make(tmp, _CONFIG_FILES)
    (dst / "config" / "host_added.txt").write_text("h\n")
    _turn_dir_into_file(staged, "config")
    return staged, dst, base


def _scenario_delete_under_write(tmp: Path):
    staged, dst, base = _make(tmp, {"d/x.py": "x\n", "keep.py": "k\n"})
    _turn_dir_into_file(staged, "d")
    (staged / "keep.py").unlink()
    return staged, dst, base


def _scenario_mixed_ok_and_refused(tmp: Path):
    staged, dst, base = _make(tmp, {"d/x.py": "x\n", "a.py": "a\n", "b.py": "b\n"})
    _turn_dir_into_file(staged, "d")
    (staged / "a.py").unlink()
    (staged / "b.py").write_text("b2\n")
    return staged, dst, base


@pytest.mark.parametrize(
    "scenario",
    [_scenario_dir_to_file, _scenario_delete_under_write, _scenario_mixed_ok_and_refused],
)
@pytest.mark.parametrize("allowed", [["**"], ["src/*"], ["a.py", "b.py", "keep.py"]])
def test_nothing_deleted_unless_single_applied_file(
    tmp_path: Path, scenario, allowed
) -> None:
    staged, dst, base = scenario(tmp_path)
    before = _files(dst)
    names_before = _all_names(dst)
    dirs_before = _dirs(dst)
    report = _run(staged, dst, base, allowed_write_paths=allowed)
    _assert_no_unapplied_loss(before, dst, report)
    for d in dirs_before - _dirs(dst):
        # a directory may vanish only if emptied by applied single-file deletes
        assert report is not None and any(
            a.startswith(d + "/") for a in report.applied
        ), d
    assert _hidden_leftovers(dst, names_before) == []
    # Files never in the staged tree (excluded or host-added) are always kept.
    for rel in ("config/.env", "config/credentials.json", "config/host_added.txt"):
        if rel in before:
            assert (dst / rel).read_text() == before[rel]
