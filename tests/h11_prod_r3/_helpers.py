"""Helpers for the r3 error-path and cap tests. Reuses the r2 rig (claude stand-in process, recording fake
dsh, files the child writes) and adds a native-outcome provider and an error-emitting claude process."""

from __future__ import annotations

import json
import threading
from collections import deque
from pathlib import Path
from typing import Any

from subagent import providers
from subagent.providers import base
from subagent.runs import Registry

from ..conftest import make_settings
from ..h11_prod._helpers import request, run_task
from ..h11_prod_r2._helpers import FRAGMENT, KEYS, Rig, leaks

__all__ = ["FRAGMENT", "KEYS", "Rig", "leaks", "NativeProvider", "native_outcome", "native_rig",
           "all_surfaces"]

NATIVE_KEY = "h11r3-native-key-5e6f7a8b9c0d1e2f"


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


class NativeRig:
    def __init__(self, tmp_path: Path, monkeypatch, key: str = NATIVE_KEY):
        self.tmp_path, self.key = tmp_path, key
        self.driver = NativeProvider()
        monkeypatch.setenv("GLM_API_KEY", key)
        monkeypatch.setattr(providers, "for_driver", lambda _: self.driver)
        self.settings = make_settings(tmp_path, run_timeout=30, trace=str(tmp_path / "trace.jsonl"))
        self.registry = Registry(self.settings, start_reaper=False)
        self.workspace = tmp_path / "ws"
        self.workspace.mkdir(exist_ok=True)

    def start(self):
        """Delegate directly (a live Run to inspect while the service still holds it)."""
        agent = self.registry.create_agent("native", self.workspace, "model", fallback="none")
        assert agent.wait_ready(5) is None
        run = agent.delegate("do work", "caller check")
        assert self.driver.spawned.wait(5), "the native provider was never spawned"
        return run

    def dispatch(self):
        """Through the production dispatcher; returns (TaskOutcome, Run)."""
        from subagent.graph.registry_dispatcher import RegistryDispatcher

        outcome = run_task(RegistryDispatcher(self.registry, self.settings),
                           request(self.workspace, "glm"))
        return outcome, (self.registry.find_run(outcome.run_id) if outcome.run_id else None)

    def close(self):
        self.registry.shutdown()


def native_rig(tmp_path, monkeypatch) -> NativeRig:
    return NativeRig(tmp_path, monkeypatch)


def all_surfaces(run, outcome=None) -> dict[str, str]:
    out = {"run.error": str(run.error), "run.error_detail": str(run.error_detail),
           "run.detail()": json.dumps(run.detail(), default=str),
           "run.summary()": json.dumps(run.summary(), default=str),
           "run.native_outcome": json.dumps(run.native_outcome, default=str),
           "run.final_response": run.final_response, "run.result_text": run.result_text,
           "repr(run)": repr(run), "run.transcript": "\n".join(run.transcript)}
    if outcome is not None:
        out["TaskOutcome"] = json.dumps(outcome.as_dict(), default=str)
    return out


