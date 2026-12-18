"""Fixtures for the P3 container-driver tests.

They reuse the P2 fake `container` CLI (tests/fakes/fake_container, extended additively with
the `execute` knob so a worker run really runs the fake claude against the volume) and the
fake claude CLI. Nothing here starts a real VM, network, proxy or Claude Code.
See wiki/status/p3/CONTRACT.md.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pytest

from subagent import config
from tests.conftest import KEEP_MISSING_ISOLATION, make_settings
from tests.p2_isolation.conftest import (  # noqa: F401
    GOOD,
    OTHER,
    TAG,
    FakeEnv,
    decoy,
    fake,
    lock_file,
    make_cfg,
    worktree,
)

NODE_TAG = "subagent-node:v1"
NODE_DIGEST = "sha256:" + "c" * 64
UPSTREAM_KEY = "upstream-secret-9f8e7d6c5b4a"
UPSTREAM_URL = "http://upstream.invalid/anthropic"
LANE = "cbox"

SCRIPT = """\
mkdir -p src
echo "VALUE = 42" > src/new.py
mkdir -p .subagent
echo "worker finished in the container" > .subagent/fake_message.txt
"""


def container_provider(**over: Any) -> dict[str, Any]:
    table: dict[str, Any] = {
        "driver": "claude",
        "base_url": UPSTREAM_URL,
        "model": "m1",
        "api_key_env": "P3_UPSTREAM_KEY",
        "isolation": "container",
        # No claude on the host: a container lane must not need one.
        "binary": "/nonexistent/host-claude",
        "pricing": {"kind": "flat_plan"},
    }
    table.update(over)
    omitted = "isolation" in over and over["isolation"] is None
    result = {k: v for k, v in table.items() if v is not None}
    if omitted:
        result[KEEP_MISSING_ISOLATION] = True
    return result


@dataclass
class ProxyRecord:
    calls: list[dict[str, Any]] = field(default_factory=list)
    started: int = 0
    stopped: int = 0


class StubProxy:
    def __init__(self, record: ProxyRecord) -> None:
        self.record = record
        self.port = 0

    def start(self) -> None:
        self.record.started += 1

    def stop(self) -> None:
        self.record.stopped += 1

    def stats(self) -> dict[str, int]:
        return {}


@pytest.fixture
def proxy(monkeypatch) -> ProxyRecord:
    """The slot proxy cannot bind a 10.77.x.1 gateway in a test: record the call instead."""
    from subagent.vm import AppleContainerBackend

    record = ProxyRecord()

    def bridge_proxy(self, vm, routes, **kwargs):
        record.calls.append({
            "slot": vm.slot, "token": vm.slot_token, "routes": list(routes), "kwargs": kwargs,
        })
        return StubProxy(record)

    monkeypatch.setattr(AppleContainerBackend, "bridge_proxy", bridge_proxy)
    return record


@pytest.fixture
def lane_env(tmp_path, fake, monkeypatch, proxy):  # noqa: F811
    """The fake container with the locked images present and the scenario script written."""
    monkeypatch.setenv("P3_UPSTREAM_KEY", UPSTREAM_KEY)
    lock = tmp_path / "vm_images.lock"
    lock.write_text(json.dumps({TAG: GOOD, NODE_TAG: NODE_DIGEST}))
    fake.add_image(NODE_TAG, NODE_DIGEST)
    script = tmp_path / "claude_scenario.sh"
    script.write_text(SCRIPT)
    fake.scenario(execute=True, claude_script=str(script))
    return fake


@pytest.fixture
def make_lane_settings(tmp_path, lane_env):
    """Settings with one container lane `cbox` and a [vm] table pointing at the fake."""

    def build(*, provider: dict[str, Any] | None = None, vm: dict[str, Any] | None = None,
              loop: dict[str, Any] | None = None, providers: dict[str, Any] | None = None):
        tables = providers if providers is not None else {
            LANE: provider if provider is not None else container_provider()
        }
        keep_missing = any(
            isinstance(table, dict) and table.get(KEEP_MISSING_ISOLATION)
            for table in tables.values()
        )
        make_settings(tmp_path, providers=tables, run_timeout=60,
                      _keep_missing_isolation=keep_missing)
        vm_table: dict[str, Any] = {
            "lock_path": str(tmp_path / "vm_images.lock"),
            "state_dir": str(tmp_path / "vmstate"),
            "canary": "off",
            "slots": 2,
            "proxy_port": 8787,
        }
        vm_table.update(vm or {})
        text = (tmp_path / "subagent.toml").read_text()
        text += "\n[vm]\n" + "".join(f"{k} = {json.dumps(v)}\n" for k, v in vm_table.items())
        if loop:
            text += "\n[loop]\n" + "".join(f"{k} = {json.dumps(v)}\n" for k, v in loop.items())
        (tmp_path / "subagent.toml").write_text(text)
        loaded = config.load(extra=tmp_path / "subagent.toml")
        loaded.session_root.mkdir(parents=True, exist_ok=True)
        return loaded

    return build


def wait(run, timeout: float = 30):
    assert run.done.wait(timeout), f"run did not finish: {run.state} {run.error}"
    return run


def read_trace(path: Path) -> list[dict[str, Any]]:
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text().splitlines() if line.strip()]


def exec_log(env: FakeEnv) -> list[dict[str, Any]]:
    path = env.state / "exec.jsonl"
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text().splitlines() if line.strip()]
