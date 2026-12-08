"""CHK11 rig: the r3 fake native driver through the real Registry, with a chosen `[providers]` table so a
test can give the run's provider a literal `api_key` (placeholder or real-looking) or an environment key.

Every key value here is built at runtime from obviously fake parts; none looks like a vendor key."""

from __future__ import annotations

import json
from collections import deque
from pathlib import Path
from typing import Any

from subagent import providers
from subagent.runs import Registry

from ..conftest import default_providers, make_settings
from ..h11_prod._helpers import request, run_task
from ..h11_prod_r3._helpers import NativeProvider, all_surfaces, leaks, native_outcome

__all__ = ["ChkRig", "all_surfaces", "leaks", "native_outcome", "fake_value", "UNSET_ENV",
           "PLACEHOLDERS", "LONG_LITERAL_LENGTHS"]

UNSET_ENV = "CHK11_UNSET_KEY_ENV"  # named by the provider, never set: the literal is the only key

# Literal `api_key` values the coordinator ruled placeholders (shorter than 12 characters).
PLACEHOLDERS = ("local", "none", "dummy", "sk-x", "chk11-elevn")  # last one is 11 characters

# Literal lengths that could be a real key and must stay redacted: the 12 boundary and a longer one.
LONG_LITERAL_LENGTHS = (12, 34)


def fake_value(length: int, tag: str = "chk11") -> str:
    """An obviously fake key of exactly `length` characters (tag + 'fake' + filler digits)."""
    base = f"{tag}-fake-"
    filler = "".join(str(i % 10) for i in range(max(0, length - len(base))))
    value = (base + filler)[:length]
    assert len(value) == length
    return value


class ChkRig:
    """A fake native driver behind a real Registry; provider `glm` is the one the run uses."""

    def __init__(self, tmp_path: Path, monkeypatch, *, literal: str | None = None,
                 env_key: str | None = None):
        self.tmp_path = tmp_path
        self.driver = NativeProvider()
        monkeypatch.setattr(providers, "for_driver", lambda _: self.driver)
        tables: dict[str, Any] = default_providers()
        glm = tables["glm"]
        if literal is not None:
            glm["api_key"] = literal
            glm["api_key_env"] = UNSET_ENV
            monkeypatch.delenv(UNSET_ENV, raising=False)
        if env_key is not None:
            monkeypatch.setenv("GLM_API_KEY", env_key)
        else:
            monkeypatch.delenv("GLM_API_KEY", raising=False)
        monkeypatch.delenv("ZAI_API_KEY", raising=False)
        self.settings = make_settings(tmp_path, tables, run_timeout=30,
                                      trace=str(tmp_path / "trace.jsonl"))
        self.registry = Registry(self.settings, start_reaper=False)
        self.workspace = tmp_path / "ws"
        self.workspace.mkdir(exist_ok=True)

    def run_native(self, snapshot: dict[str, Any], prompt: str = "do work"):
        """Delegate directly and wait for the run to settle; returns the Run."""
        self.driver.results = deque([snapshot])
        agent = self.registry.create_agent("native", self.workspace, "model", provider="glm",
                                           fallback="none")
        assert agent.wait_ready(5) is None
        run = agent.delegate(prompt, "caller check")
        assert self.driver.spawned.wait(5), "the native provider was never spawned"
        _wait(run)
        return run

    def dispatch(self, snapshot: dict[str, Any]):
        """Through the production dispatcher; returns (TaskOutcome, Run)."""
        from subagent.graph.registry_dispatcher import RegistryDispatcher

        self.driver.results = deque([snapshot])
        outcome = run_task(RegistryDispatcher(self.registry, self.settings),
                           request(self.workspace, "glm"))
        return outcome, (self.registry.find_run(outcome.run_id) if outcome.run_id else None)

    def close(self):
        self.registry.shutdown()


def _wait(run, seconds: float = 10.0):
    import time

    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if run.state != "working" and run.phase == "done":
            return run
        time.sleep(0.02)
    raise AssertionError(f"run did not settle: state={run.state}")


def dumps(obj: Any) -> str:
    return json.dumps(obj, default=str)
