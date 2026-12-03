"""r3 fixtures: the r1 fixtures, plus a way to pick the archive style the fake emits.

`tar_style` scenario: "bare" (r1/r2: names without ./), "dot" (python-built, ./ names, a ./ root
entry, as real tar writes them) and "real" (the real /usr/bin/tar over the volume directory with the
production form `-cf - -C <dir> .`).
"""

from __future__ import annotations

import os

import pytest

from ..p2_isolation.conftest import (  # noqa: F401
    FAKE,
    GOOD,
    OTHER,
    TAG,
    TOKEN,
    FakeEnv,
    backend,
    cfg,
    decoy,
    fake,
    flag,
    lock_file,
    make_backend,
    make_cfg,
    new_slot,
    worktree,
)

HAVE_REAL_TAR = os.path.exists("/usr/bin/tar")
needs_real_tar = pytest.mark.skipif(not HAVE_REAL_TAR, reason="no /usr/bin/tar")


def snapshot(root):
    return {str(p.relative_to(root)): (p.read_bytes() if p.is_file() and not p.is_symlink()
                                       else None)
            for p in sorted(root.rglob("*"))}


def assert_normalised(refused):
    """Refusal keys that can be normalised are: no ./ prefix, no trailing /, no root entry."""
    for key in refused:
        assert key not in {".", "./", ""}, key
        if ".." in key.split("/") or key.startswith("/"):
            continue  # cannot be normalised: the raw name is kept, and can never match a baseline
        assert not key.startswith("./") and not key.endswith("/"), key
