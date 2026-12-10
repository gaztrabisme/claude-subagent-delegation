"""Fixtures for the await-done-fence tests: the locked close rig plus hooks that hold a worker
inside one named stage and a snapshot of the run taken the instant `run.done` is set."""

from __future__ import annotations

import json
import threading

import pytest

from subagent import runs as runs_module
from subagent.runs import Agent

from ..await_done._support import harness  # noqa: F401 - pytest fixture
from ..await_done_close.conftest import Rig, rig  # noqa: F401 - pytest fixture

HOLD_TIMEOUT = 8


class Hold:
    """Blocks the first worker-thread call of a stage until `proceed` is set (bounded)."""

    def __init__(self):
        self.entered = threading.Event()
        self.proceed = threading.Event()
        self._once = threading.Lock()
        self._used = False

    def enter(self) -> None:
        if threading.current_thread() is threading.main_thread():
            return
        with self._once:
            if self._used:
                return
            self._used = True
        self.entered.set()
        self.proceed.wait(HOLD_TIMEOUT)


def hold_stage(monkeypatch, stage: str) -> Hold:
    hold = Hold()
    if stage == "verification":
        real = runs_module.run_verification

        def run_verification(*a, **k):
            hold.enter()
            return real(*a, **k)

        monkeypatch.setattr(runs_module, "run_verification", run_verification)
    else:
        attr = {"ingest": "_ingest", "account": "_account"}[stage]
        real_method = getattr(Agent, attr)

        def method(self, *a, **k):
            hold.enter()
            return real_method(self, *a, **k)

        monkeypatch.setattr(Agent, attr, method)
    return hold


def view(run) -> dict:
    """Every run field the fence covers, in comparable form."""
    return {
        "detail": json.loads(json.dumps(run.detail(), default=str)),
        "usage": run.usage.as_dict(),
        "turns": len(run.turn_log),
        "pre_verify_result": json.dumps(run.pre_verify_result, default=str, sort_keys=True),
        "state": run.state,
        "finish_reason": run.finish_reason,
        "error": run.error,
        "verification": (run.verification_result.as_dict()
                         if run.verification_result is not None else None),
        "result_text": run.result_text,
    }


def snapshot_at_done(rg, run) -> dict:
    """Capture `view(run)` and the run's trace text at the moment `run.done` is set."""
    snap: dict = {}
    original = run.done

    class SnapEvent(threading.Event):
        def set(self_inner):  # noqa: N805
            if "view" not in snap:
                snap["view"] = view(run)
                snap["trace"] = trace_text(rg, run)
            original.set()
            super().set()

    run.done = SnapEvent()
    return snap


def trace_text(rg, run) -> list[str]:
    if not rg.trace_path.exists():
        return []
    return [x for x in rg.trace_path.read_text().splitlines()
            if x.strip() and json.loads(x).get("run_id") == run.run_id]


def cap_join(monkeypatch, agent, seconds: float = 0.5):
    real_join = agent._thread.join
    monkeypatch.setattr(
        agent._thread, "join", lambda timeout=None: real_join(min(timeout or seconds, seconds)))
    return real_join


@pytest.fixture
def stage_hold(monkeypatch):
    def make(stage):
        return hold_stage(monkeypatch, stage)

    return make
