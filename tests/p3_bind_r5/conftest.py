"""Fixtures for the P3-BIND r5 tests: the r4/r3 fixtures (r3 fake CLI with labels and the real
`inspect` shape, autouse), the P3-BIND runs.py lane fixtures (real `bridge_proxy`, stubbed
BridgeProxy class) and hooks on the holder's CLI calls."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import pytest

from subagent.vm import IsolationError
from tests.p3_bind.conftest import (  # noqa: F401
    EMPTY,
    LANE,
    lane_env,
    make_lane_settings,
    proxy,
)
from tests.p3_bind_r4.conftest import (  # noqa: F401
    GOOD,
    HOLDER,
    LABEL_KEY,
    TAG,
    TOKEN,
    backend,
    cfg,
    container,
    decoy,
    destructive_calls,
    fake,
    flag,
    fresh,
    holder_run_calls,
    lock_file,
    make_backend,
    make_cfg,
    new_slot,
    on_holder_run,
    r3_cli,
    raising,
    seed,
    worktree,
)

FOREIGN_IMAGE = "someone/else:latest"


def seed_foreign(fake, slot: int, *, state: str = "running",  # noqa: F811
                 labels: dict[str, str] | None = None) -> str:
    """A container with the holder name that this tool did not make, on another network
    (so the slot network can be created and later deleted)."""
    return seed(fake, slot, state=state, labels=labels, network="default")


def other_calls_for(fake, name: str, since: int = 0) -> list[list[str]]:  # noqa: F811
    return [c["argv"] for c in fake.calls()[since:]
            if c["sub"] in ("kill", "stop", "rm", "delete") and name in c["argv"]]


@pytest.fixture
def on_holder_inspect(monkeypatch):
    """Install `hook(real, argv, kw, n)` in place of the holder's container `inspect` CLI call on
    a backend object (`n` counts those calls from 1). Every other CLI call goes to the fake."""
    def install(be, slot: int, hook: Callable[..., Any]) -> None:
        real = be._run_cli
        name = HOLDER.format(slot)
        count = [0]

        def call(argv, **kw):
            argv = list(argv)
            if argv[:1] == ["inspect"] and argv[-1] == name:
                count[0] += 1
                return hook(real, argv, kw, count[0])
            return real(argv, **kw)

        monkeypatch.setattr(be, "_run_cli", call)
    return install


def inspect_error(kind: str):
    """One way a container inspect can fail without saying "no such container"."""
    if kind in ("timeout", "cli_failed"):
        def fail(real, argv, kw):
            raise IsolationError(kind, "simulated")
        return fail
    payload = {"garbage": b"not json", "empty": b"", "bare-object":
               b'{"configuration": {"labels": {}}, "status": {"state": "stopped"}}'}[kind]

    def bad(real, argv, kw):
        return 0, payload, b""
    return bad
