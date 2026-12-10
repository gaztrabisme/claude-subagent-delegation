"""AWAIT-DONE-CLOSE: Agent.close() and the worker never both finish one run."""

from __future__ import annotations

import threading
import time

from subagent.runs import Agent, Run


def _force_overlap(monkeypatch):
    """Make close() (main thread) and the worker thread both reach the done-file write.

    The first thread to read `done_file_written` waits (bounded) for a second reader; the worker
    is held before its finish until the first reader is in. A finisher that excludes the other
    simply lets the bounded waits expire; one that does not, writes twice.
    """
    first_in = threading.Event()
    second_in = threading.Event()
    state = {"readers": 0}
    gate = threading.Lock()
    real_get = Run.__getattribute__

    def getattribute(run, name):
        value = real_get(run, name)
        if name == "done_file_written" and not value:
            with gate:
                state["readers"] += 1
                index = state["readers"]
            if index == 1:
                first_in.set()
                second_in.wait(1.5)
            elif index == 2:
                second_in.set()
        return value

    real_finish = Agent._finish

    def finish(self, run):
        if threading.current_thread() is not threading.main_thread():
            first_in.wait(1.5)
        return real_finish(self, run)

    monkeypatch.setattr(Run, "__getattribute__", getattribute)
    monkeypatch.setattr(Agent, "_finish", finish)


def _force_close_first(monkeypatch, rig, run_id):
    """Hold the worker's finish until close() has written the done file (bounded wait)."""
    real_finish = Agent._finish
    path = rig.h.done_path(run_id)

    def finish(self, run):
        if threading.current_thread() is not threading.main_thread():
            deadline = time.monotonic() + 1.5
            while not path.exists() and time.monotonic() < deadline:
                threading.Event().wait(0.01)
        return real_finish(self, run)

    monkeypatch.setattr(Agent, "_finish", finish)


def _settle(agent):
    agent._thread.join(timeout=6)


def test_close_racing_the_worker_finish_writes_one_done_file(rig, monkeypatch):
    agent = rig.agent()
    run = rig.submit(agent)
    assert rig.started.wait(5)
    _force_overlap(monkeypatch)
    agent.close()
    _settle(agent)
    assert run.done.is_set()
    finals = [p for p in rig.replaced if p.endswith(f"{run.run_id}.json")]
    assert len(finals) == 1, finals


def test_close_racing_the_worker_leaves_one_consistent_outcome(rig, monkeypatch):
    agent = rig.agent()
    run = rig.submit(agent)
    assert rig.started.wait(5)
    _force_overlap(monkeypatch)
    agent.close()
    _settle(agent)
    assert run.done.is_set()
    done = rig.done_json(run)
    detail = run.detail()
    records = rig.trace_records(run)
    assert len(records) == 1, records
    for field in ("state", "finish_reason", "error"):
        assert done[field] == detail[field], field
    assert done["state"] == records[0]["state"] == "cancelled"
    assert done["finish_reason"] is not None
    assert done["finish_reason"] == records[0]["finish_reason"]


def test_close_racing_the_worker_sets_each_final_field_once(rig, monkeypatch):
    agent = rig.agent()
    run = rig.submit(agent)
    assert rig.started.wait(5)
    _force_overlap(monkeypatch)
    agent.close()
    _settle(agent)
    assert run.done.is_set()
    assert rig.violations == []


def test_close_finishing_first_leaves_a_done_file_that_matches_the_trace(rig, monkeypatch):
    agent = rig.agent()
    run = rig.submit(agent)
    assert rig.started.wait(5)
    _force_close_first(monkeypatch, rig, run.run_id)
    agent.close()
    _settle(agent)
    done = rig.done_json(run)
    records = rig.trace_records(run)
    assert len(records) == 1, records
    assert done["finish_reason"] is not None
    for field in ("state", "finish_reason", "error"):
        assert done[field] == records[0][field] == run.detail()[field], field
    assert len([p for p in rig.replaced if p.endswith(f"{run.run_id}.json")]) == 1


def test_close_finishing_first_is_not_amended_by_the_worker(rig, monkeypatch):
    agent = rig.agent()
    run = rig.submit(agent)
    assert rig.started.wait(5)
    _force_close_first(monkeypatch, rig, run.run_id)
    agent.close()
    _settle(agent)
    assert run.done.is_set()
    assert rig.violations == []
