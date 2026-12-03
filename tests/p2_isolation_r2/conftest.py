"""r2 fixtures: the r1 fixtures, reused unchanged (see wiki/status/p2/CONTRACT.md, section r2)."""

from __future__ import annotations

from ..p2_isolation.conftest import (  # noqa: F401
    FAKE,
    GOOD,
    HOST_SECRETS,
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
    spawned,
    worktree,
)
