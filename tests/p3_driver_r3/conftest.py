"""P3 round 3 fixtures: the r1 ones, re-exported, plus real-tar helpers."""

from __future__ import annotations

import os

import pytest

from tests.p3_driver.conftest import (  # noqa: F401
    GOOD,
    LANE,
    TAG,
    decoy,
    fake,
    lane_env,
    lock_file,
    make_cfg,
    make_lane_settings,
    proxy,
    worktree,
)

HAVE_REAL_TAR = os.path.exists("/usr/bin/tar")
needs_real_tar = pytest.mark.skipif(not HAVE_REAL_TAR, reason="no /usr/bin/tar")
BIG = 11 * 1024 * 1024  # over staging.DEFAULT_MAX_FILE_BYTES


def snapshot(root):
    """Every path under root with its bytes (None for non-regular files)."""
    return {
        str(p.relative_to(root)): (p.read_bytes() if p.is_file() and not p.is_symlink() else None)
        for p in sorted(root.rglob("*")) if ".git" not in p.relative_to(root).parts[:1]
    }
