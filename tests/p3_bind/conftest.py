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


import pytest  # noqa: E402


class _RunProxy:
    """Stands in for the real BridgeProxy (a test cannot bind 10.77.x.1); records the
    containers that exist when it is built and when it is started."""

    record: dict[str, Any] = {}

    def __init__(self, *args, **kwargs):
        self.port = 0
        self.kwargs = kwargs
        self._snap("built")

    @classmethod
    def _snap(cls, key: str) -> None:
        env = cls.record["fake"]
        cls.record[key].append(
            {n: c["state"] for n, c in env.state_json()["containers"].items()})

    def start(self) -> None:
        self._snap("started")
        self.record["start_calls"] += 1

    def stop(self) -> None:
        self.record["stop_calls"] += 1

    def stats(self) -> dict[str, int]:
        return {}


@pytest.fixture
def proxy(monkeypatch, fake):  # noqa: F811
    """Overrides the P3 fixture of the same name: the REAL `AppleContainerBackend.bridge_proxy`
    runs (so it must start the holder itself); only the BridgeProxy class is replaced."""
    _RunProxy.record = {"fake": fake, "built": [], "started": [], "start_calls": 0,
                        "stop_calls": 0}
    monkeypatch.setattr("subagent.vm.BridgeProxy", _RunProxy)
    return _RunProxy.record
