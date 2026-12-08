"""Fixtures for the P3-BIND r6 tests: the r5 fixtures (r3 fake CLI with labels and the real
`inspect` shape, autouse; lane fixtures; holder CLI hooks) reused unchanged."""

from __future__ import annotations

from tests.p3_bind_r5.conftest import (  # noqa: F401
    EMPTY,
    FOREIGN_IMAGE,
    GOOD,
    HOLDER,
    LABEL_KEY,
    LANE,
    TAG,
    TOKEN,
    backend,
    cfg,
    container,
    decoy,
    fake,
    flag,
    fresh,
    holder_run_calls,
    inspect_error,
    lane_env,
    lock_file,
    make_backend,
    make_cfg,
    make_lane_settings,
    new_slot,
    on_holder_inspect,
    on_holder_run,
    other_calls_for,
    proxy,
    r3_cli,
    raising,
    seed,
    seed_foreign,
    worktree,
)
