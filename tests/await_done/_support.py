"""Offline harness for the await-done tests: the MCP server module wired to a Registry whose
child processes are in-process fakes, plus helpers to read and watch the completion file."""

from __future__ import annotations

import importlib
import json
import threading
from pathlib import Path
from typing import Any, Callable

import anyio
import pytest

from subagent import config
from subagent.providers import claude as claude_provider
from subagent.runs import Registry

from ..conftest import make_settings
from ..test_runs import FakeProcess, _result

SECRET = "sk-await-done-SECRET-0123456789abcdef"
FINAL_STATES = ("completed", "completed_unverified", "failed", "cancelled")


class Harness:
    """`module` is subagent.mcp_server bound to a test registry. `events` builds the child's
    stream-json events per spawn; `gate` (when set) holds the child until the run is killed."""

    def __init__(self, module, settings, registry):
        self.module = module
        self.settings = settings
        self.registry = registry
        self.events: Callable[[], list[dict[str, Any]]] = lambda: _result("done")
        self.gate: threading.Event | None = None

    @property
    def done_dir(self) -> Path:
        return Path(self.settings.session_root) / "done"

    def done_path(self, run_id: str) -> Path:
        return self.done_dir / f"{run_id}.json"

    def delegate(self, tmp_path: Path, **kwargs):
        kwargs.setdefault("wait_seconds", 10)
        kwargs.setdefault("verification", "true")

        async def call():
            return await self.module.delegate(task="do it", workspace=str(tmp_path), **kwargs)

        return anyio.run(call)

    def await_run(self, run_id: str, wait_seconds: float = 10):
        async def call():
            return await self.module.await_run(run_id=run_id, wait_seconds=wait_seconds)

        return anyio.run(call)

    def cont(self, agent_id: str, message: str, **kwargs):
        kwargs.setdefault("wait_seconds", 10)

        async def call():
            return await self.module.continue_agent(
                agent_id=agent_id, message=message, **kwargs)

        return anyio.run(call)

    def cancel(self, agent_id: str):
        async def call():
            return await self.module.cancel(agent_id=agent_id)

        return anyio.run(call)


@pytest.fixture
def harness(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("GLM_API_KEY", SECRET)
    settings = make_settings(tmp_path)
    monkeypatch.setenv(config.CONFIG_ENV, str(tmp_path / "subagent.toml"))
    module = importlib.import_module("subagent.mcp_server")
    registry = Registry(settings, start_reaper=True)
    h = Harness(module, settings, registry)

    def spawn(argv, env, cwd):
        return FakeProcess(h.events(), argv, env, gate=h.gate)

    monkeypatch.setattr(claude_provider, "_spawn_claude", spawn)
    monkeypatch.setattr(module, "settings", settings)
    monkeypatch.setattr(module, "registry", registry)
    yield h
    if h.gate is not None:
        h.gate.set()
    registry.shutdown()


def read_done(h: Harness, run_id: str) -> dict[str, Any]:
    return json.loads(h.done_path(run_id).read_text(encoding="utf-8"))
