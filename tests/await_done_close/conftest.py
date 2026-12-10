"""Fixtures for the await-done-close tests: the locked await_done harness plus a controllable
child process, a real trace file on the agent and a watcher on the run's final fields."""

from __future__ import annotations

import json
import os
import threading
from pathlib import Path

import pytest

from subagent import config
from subagent.providers import claude as claude_provider
from subagent.runs import Run
from subagent.telemetry.trace import Trace

from ..await_done._support import harness  # noqa: F401 - pytest fixture
from ..test_runs import _result

FINAL_FIELDS = ("state", "error", "finish_reason")


class Proc:
    """A child that announces it started, then waits on `release`. `kill` releases it unless
    the child was built as one that ignores kill (a stuck worker)."""

    def __init__(self, events, release: threading.Event, started: threading.Event, stuck: bool):
        self._events = events
        self._release = release
        self._started = started
        self._stuck = stuck
        self.argv: list[str] = []
        self.env: dict[str, str] = {}

    def events(self):
        self._started.set()
        self._release.wait(timeout=9)
        yield from self._events

    def kill(self) -> None:
        if not self._stuck:
            self._release.set()


class Rig:
    def __init__(self, h, tmp_path: Path, monkeypatch):
        self.h = h
        self.tmp_path = tmp_path
        self.monkeypatch = monkeypatch
        self.release = threading.Event()
        self.started = threading.Event()
        self.stuck = False
        self.trace_path = tmp_path / "trace-close.jsonl"
        self.violations: list[tuple[str, object, object]] = []
        self.replaced: list[str] = []
        self.hold_write = False
        self.done_seen = threading.Event()
        monkeypatch.setattr(
            claude_provider, "_spawn_claude",
            lambda argv, env, cwd: Proc(_result("done"), self.release, self.started, self.stuck),
        )
        self._watch_final_fields()
        self._count_replaces()

    def _watch_final_fields(self) -> None:
        real = Run.__setattr__
        violations = self.violations

        def setattr_(run, name, value):
            if name in FINAL_FIELDS and "done" in run.__dict__ and run.done.is_set():
                old = run.__dict__.get(name)
                if old != value:
                    violations.append((name, old, value))
            real(run, name, value)

        self.monkeypatch.setattr(Run, "__setattr__", setattr_)

    def _count_replaces(self) -> None:
        real = os.replace
        replaced = self.replaced
        done_dir = str(self.h.done_dir)
        rig = self

        def replace(src, dst, *a, **k):
            if str(dst).startswith(done_dir) and str(dst).endswith(".json"):
                replaced.append(str(dst))
                if rig.hold_write and threading.current_thread() is not threading.main_thread():
                    # The worker stalls inside its write until some thread says the run is done
                    # (bounded): a run must not be announced done while its file is missing.
                    rig.done_seen.wait(1.5)
            return real(src, dst, *a, **k)

        self.monkeypatch.setattr(os, "replace", replace)

    def agent(self):
        agent = self.h.registry.create_agent("t", self.tmp_path, "glm-5.3[1m]")
        assert agent.wait_ready(5) is None
        agent.trace = Trace(self.trace_path)
        return agent

    def submit(self, agent, text="work") -> Run:
        run = agent.submit(text, verification="true")
        order = self.order = getattr(self, "order", {})
        seen = self.done_seen
        path = self.h.done_path(run.run_id)

        class RecordingEvent(threading.Event):
            def set(self_inner):  # noqa: N805
                order.setdefault(run.run_id, path.exists())
                seen.set()
                super().set()

        run.done = RecordingEvent()
        return run

    def done_json(self, run) -> dict:
        return json.loads(self.h.done_path(run.run_id).read_text(encoding="utf-8"))

    def trace_records(self, run) -> list[dict]:
        if not self.trace_path.exists():
            return []
        rows = [json.loads(x) for x in self.trace_path.read_text().splitlines() if x.strip()]
        return [r for r in rows if r.get("kind") == "run" and r.get("run_id") == run.run_id]

    def done_files_written_before_done(self, run) -> bool:
        return self.order.get(run.run_id) is True


@pytest.fixture
def rig(harness, tmp_path, monkeypatch):  # noqa: F811
    monkeypatch.setenv(config.CONFIG_ENV, str(tmp_path / "subagent.toml"))
    r = Rig(harness, tmp_path, monkeypatch)
    yield r
    r.release.set()
