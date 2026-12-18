"""CHK11 rig: the r3 fake native driver through the real Registry, with a chosen `[providers]` table so a
test can give the run's provider a literal `api_key` (placeholder or real-looking) or an environment key.

Every key value here is built at runtime from obviously fake parts; none looks like a vendor key."""

from __future__ import annotations

import json
import threading
from collections import deque
from pathlib import Path
from typing import Any

from subagent import providers
from subagent.providers import base
from subagent.runs import Registry

from ..conftest import default_providers, make_settings

__all__ = ["ChkRig", "native_outcome", "fake_value", "UNSET_ENV", "PLACEHOLDERS",
           "LONG_LITERAL_LENGTHS"]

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


def native_outcome(state: str = "completed", **extra: Any) -> dict[str, Any]:
    return {"state": state, "phase": "done", "finish_reason": "service_finished",
            "result": "service result",
            "verification": {"command": "native check", "passed": True, "reason": "passed",
                             "duration_seconds": 0.5, "exit_code": 0, "output_tail": "ok",
                             "service_check_id": "check-7"},
            "uat": [], **extra}


class _Proc:
    def __init__(self, events):
        self._events = events
        self.argv, self.env = [], {}

    def events(self):
        yield from self._events

    def kill(self):
        pass


class NativeProvider:
    """A service-style driver whose result events carry a native `outcome` snapshot."""

    name = "fake-native"
    needs_api_key = False
    prompt_on_stdin = False

    def __init__(self):
        self.capabilities = base.ProviderCapabilities(
            run_context=True, native_outcome=True, native_verification=True, native_usage=True,
            cancel=True, poll=True)
        self.results: deque = deque()
        self.poll_results: deque = deque()
        self.spawned = threading.Event()
        self.polled = threading.Event()
        self.processes: list[_Proc] = []

    def guard(self, settings, cfg):
        return "native"

    def boot(self, settings, agent_id, cfg):
        return None, base.Session(provider=cfg.name)

    def spawn(self, cfg, settings, agent_id, prompt, cwd, session, model, *, context):
        result = self.results.popleft()
        session.session_id = "service-agent"
        session.data["run_id"] = "service-run"
        self.processes.append(_Proc([{"type": "result", "session_id": "service-agent",
                                      "outcome": result}]))
        self.spawned.set()
        return self.processes[-1]

    def refusal(self, cfg, events):
        return None

    def cancel(self, session, *, reason, kind):
        pass

    def poll(self, session):
        self.polled.set()
        return self.poll_results.popleft() if self.poll_results else None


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
