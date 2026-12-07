"""Fixtures for the P3-BIND tests: the P2 fake `container` CLI and the P3 lane fixtures."""

from __future__ import annotations

from typing import Any

from tests.p2_isolation.conftest import (  # noqa: F401
    GOOD,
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
from tests.p3_driver.conftest import (  # noqa: F401
    LANE,
    lane_env,
    make_lane_settings,
    proxy,
)

EMPTY = {"networks": [], "volumes": [], "containers": []}


def holder_runs(fake: FakeEnv, slot: int | None = None) -> list[dict[str, Any]]:
    """Every `container run` that is neither the worker, a verify run, a helper nor a canary."""
    out = []
    for call in fake.runs():
        name = str(call["parsed"]["other"].get("name", ""))
        if name.startswith(("subagent-run-", "subagent-verify-", "subagent-xfer-",
                            "subagent-canary-")):
            continue
        if slot is None or name.endswith(f"-{slot}"):
            out.append(call)
    return out
