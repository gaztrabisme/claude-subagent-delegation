"""SV-95: kernel_path never opens the path itself on the normal route, and its fallback
(ambiguous case, unreadable parent, root) still returns the on-disk case or refuses."""
import os
import sys
from pathlib import Path

import pytest

from subagent import config

mac = pytest.mark.skipif(sys.platform != "darwin", reason="macOS F_GETPATH route")


@mac
def test_control_case_is_taken_from_the_listing(tmp_path):
    (tmp_path / "MixedDir").mkdir()
    base = config.kernel_path(tmp_path)
    assert config.kernel_path(tmp_path / "mixeddir") == base / "MixedDir"


@mac
def test_ambiguous_name_falls_back_to_the_on_disk_case(tmp_path, monkeypatch):
    (tmp_path / "Foo").mkdir()
    base = config.kernel_path(tmp_path)
    real = os.listdir
    # a case-sensitive parent holding two entries that fold together (simulated listing)
    monkeypatch.setattr(config.os, "listdir", lambda d: ["FOO", "Foo"] if Path(d).name == tmp_path.name else real(d))
    got = config.kernel_path(tmp_path / "foo")
    assert got == base / "Foo", got


@mac
def test_listing_denied_still_gives_the_on_disk_case(tmp_path):
    parent = tmp_path / "P"
    (parent / "Sub").mkdir(parents=True)
    base = config.kernel_path(tmp_path)
    parent.chmod(0o111)  # searchable, not listable
    try:
        got = config.kernel_path(tmp_path / "p" / "sub")
    finally:
        parent.chmod(0o755)
    assert got == base / "P" / "Sub", got


@mac
def test_unreadable_parent_refuses_by_name_or_keeps_the_on_disk_case(tmp_path):
    parent = tmp_path / "Locked"
    (parent / "Sub").mkdir(parents=True)
    base = config.kernel_path(tmp_path)
    parent.chmod(0)
    try:
        try:
            got = config.kernel_path(tmp_path / "locked" / "sub")
        except ValueError as exc:
            assert "locked" in str(exc).lower()
            return
    finally:
        parent.chmod(0o755)
    assert got == base / "Locked" / "Sub", got


def test_root_works():
    assert config.kernel_path("/") == Path("/")
    assert config.kernel_path("/nonexistent-sv95-x") == Path("/nonexistent-sv95-x")
