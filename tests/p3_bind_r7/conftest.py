"""Fixtures for the P3-BIND r7 tests: the r6/r5 fixtures (r3 fake CLI with labels and the real
`inspect` shape, autouse; lane fixtures) plus a per-test slot token and a class-level hook that
makes the holder's container inspect unreadable for every backend object, including the one
runs.py builds."""

from __future__ import annotations

import uuid

import pytest

from tests.p3_bind_r6.conftest import (  # noqa: F401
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


@pytest.fixture
def tok() -> str:
    return f"slot-token-{uuid.uuid4().hex}"


@pytest.fixture
def garble_holder_inspect(monkeypatch):
    """From now on, `container inspect subagent-hold-<slot>` exits 0 and prints garbage, on every
    AppleContainerBackend object."""
    from subagent.vm import AppleContainerBackend

    def install(slot: int = 1) -> None:
        name = HOLDER.format(slot)
        original = AppleContainerBackend._run_cli

        def run_cli(self, argv, **kw):
            argv = list(argv)
            if argv[:1] == ["inspect"] and argv[-1] == name:
                return 0, b"not json at all", b""
            return original(self, argv, **kw)

        monkeypatch.setattr(AppleContainerBackend, "_run_cli", run_cli)
    return install
