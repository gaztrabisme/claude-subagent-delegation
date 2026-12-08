"""Fixtures for the P3-BIND r8 tests: the r7 fixtures (r3 fake CLI with labels and the real
`inspect` shape, autouse; unique slot tokens) plus a way to rewrite the holder's inspect rows and
a switch back to the shared fake CLI."""

from __future__ import annotations

import json
import sys
from collections.abc import Callable
from typing import Any

import pytest

from tests.p2_isolation.conftest import FAKE as SHARED_FAKE
from tests.p3_bind_r7.conftest import (  # noqa: F401
    EMPTY,
    HOLDER,
    LABEL_KEY,
    TAG,
    TOKEN,
    backend,
    cfg,
    container,
    decoy,
    fake,
    flag,
    fresh,
    lock_file,
    make_backend,
    make_cfg,
    new_slot,
    on_holder_inspect,
    on_holder_run,
    other_calls_for,
    r3_cli,
    seed,
    tok,
    worktree,
)


@pytest.fixture
def shared_cli(fake, r3_cli):  # noqa: F811
    """Point `container` back at the shared fake (tests/fakes/fake_container), after the
    autouse r3 switch has run."""
    wrapper = fake.bin / "container"
    wrapper.write_text(
        f"#!/bin/sh\nFAKE_CONTAINER_STATE={fake.state} exec {sys.executable} {SHARED_FAKE} \"$@\"\n")
    return fake


@pytest.fixture
def rewrite_holder_inspect(on_holder_inspect):  # noqa: F811
    """Replace the output of `container inspect subagent-hold-<slot>` on one backend object
    with `shape(rows)`, where `rows` is what the fake really printed (a list of one row).
    A non-zero exit from the fake (no container) passes through unchanged."""
    def install(be, slot: int, shape: Callable[[list[dict[str, Any]]], Any]) -> None:
        def hook(real, argv, kw, n):
            code, out, err = real(argv, **kw)
            if code != 0:
                return code, out, err
            rows = json.loads(out)
            return 0, json.dumps(shape(rows)).encode(), err
        on_holder_inspect(be, slot, hook)
    return install
