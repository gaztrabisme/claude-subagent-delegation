"""Fixtures for the P3-BIND r2 tests: the P3-BIND fixtures plus a scripted `container inspect`."""

from __future__ import annotations

import json
from typing import Any

import pytest

from tests.p3_bind.conftest import (  # noqa: F401
    GOOD,
    TAG,
    TOKEN,
    backend,
    cfg,
    decoy,
    fake,
    flag,
    holder_runs,
    lock_file,
    make_backend,
    make_cfg,
    new_slot,
    worktree,
)

HOLDER = "subagent-hold-{}"

# Real `container inspect <name>` output of the Apple `container` CLI 1.7.1, captured live on
# 2026-12-07 (wiki/status/p2-canary/P3-BIND-LIVE.md), trimmed to the keys that matter and with
# machine-specific values (addresses, MACs, dates, digests, environment) replaced. `status` is
# an OBJECT; the run state is `status.state`.
REAL_RUNNING = [{
    "configuration": {
        "id": "subagent-hold-1", "readOnly": True, "capDrop": ["ALL"], "capAdd": [],
        "networks": [{"network": "subagent-net-1",
                      "options": {"hostname": "subagent-hold-1", "mtu": 1280}}],
        "initProcess": {"arguments": ["sleep", "86400"], "executable": "docker-entrypoint.sh"},
    },
    "id": "subagent-hold-1",
    "status": {
        "networks": [{"network": "subagent-net-1", "ipv4Address": "10.0.0.2/29",
                      "ipv4Gateway": "10.0.0.1", "variant": "reserved"}],
        "startedDate": "2000-01-01T00:00:00Z",
        "state": "running",
    },
}]
REAL_STOPPED = [{
    "configuration": REAL_RUNNING[0]["configuration"],
    "id": "subagent-hold-1",
    "status": {"networks": [], "startedDate": "2000-01-01T00:00:00Z", "state": "stopped"},
}]


def with_state(state: Any) -> list[dict[str, Any]]:
    row = json.loads(json.dumps(REAL_RUNNING))
    row[0]["status"]["state"] = state
    return row


def without_state() -> list[dict[str, Any]]:
    row = json.loads(json.dumps(REAL_RUNNING))
    del row[0]["status"]["state"]
    return row


def with_status(status: Any) -> list[dict[str, Any]]:
    row = json.loads(json.dumps(REAL_RUNNING))
    row[0]["status"] = status
    return row


def without_status() -> list[dict[str, Any]]:
    row = json.loads(json.dumps(REAL_RUNNING))
    del row[0]["status"]
    return row


def raw(payload: Any) -> bytes:
    return payload if isinstance(payload, bytes) else json.dumps(payload).encode()


class Script:
    """Replaces the output of `container inspect <holder>` (container, not network/volume)
    with scripted payloads, one per call; once exhausted (or when `forever` is set) the last
    payload repeats, or the real fake CLI answers when `fallthrough` is true."""

    def __init__(self, payloads: list[bytes], *, forever: bool, backend: Any) -> None:
        self.payloads = list(payloads)
        self.forever = forever
        self.calls = 0
        self._real = backend._run_cli

    def __call__(self, argv, **kw):
        argv = list(argv)
        if len(argv) == 2 and argv[0] == "inspect" and argv[1].startswith("subagent-hold-"):
            self.calls += 1
            if self.payloads:
                payload = self.payloads[0] if self.forever else self.payloads.pop(0)
                return 0, payload, b""
        return self._real(argv, **kw)


@pytest.fixture
def script(backend, monkeypatch):
    def install(*payloads: Any, forever: bool = False) -> Script:
        s = Script([raw(p) for p in payloads], forever=forever, backend=backend)
        monkeypatch.setattr(backend, "_run_cli", s)
        return s
    return install
