"""S0 step 1 review round 2, F4 (wiki/status/s0/findings-step1.md).

Class rule: NO_EDIT needs a CERTAIN zero. When no change is seen but some file could
not be hashed (over the size cap, or not a regular file) and its size and mtime are
unchanged, the count is unknown (None), never 0. A change that is seen is still counted.
"""
from __future__ import annotations

import os
from pathlib import Path

from subagent import runs


def _edit_keep_stat(f: Path, text: str) -> None:
    st = f.stat()
    f.write_text(text)
    os.utime(f, ns=(st.st_atime_ns, st.st_mtime_ns))


def test_unhashed_same_stat_file_makes_zero_unknown(tmp_path: Path, monkeypatch):
    monkeypatch.setattr(runs, "_SNAPSHOT_HASH_MAX_BYTES", 4)
    big = tmp_path / "big.bin"
    big.write_text("aaaaaaaa\n")
    before = runs._snapshot_workspace(tmp_path)
    _edit_keep_stat(big, "bbbbbbbb\n")
    after = runs._snapshot_workspace(tmp_path)
    assert runs._changed_file_count(before, after) is None


def test_seen_change_is_counted_even_with_unhashed_files(tmp_path: Path, monkeypatch):
    monkeypatch.setattr(runs, "_SNAPSHOT_HASH_MAX_BYTES", 4)
    (tmp_path / "big.bin").write_text("aaaaaaaa\n")
    before = runs._snapshot_workspace(tmp_path)
    (tmp_path / "new.txt").write_text("x")
    after = runs._snapshot_workspace(tmp_path)
    assert runs._changed_file_count(before, after) == 1


def test_all_hashed_and_unchanged_is_a_certain_zero(tmp_path: Path):
    (tmp_path / "a.txt").write_text("a")
    before = runs._snapshot_workspace(tmp_path)
    after = runs._snapshot_workspace(tmp_path)
    assert runs._changed_file_count(before, after) == 0
