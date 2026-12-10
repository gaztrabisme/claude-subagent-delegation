"""AWAIT-DONE-FENCE: nothing about a run changes once `run.done` is set."""

from __future__ import annotations

import json
import threading

import pytest

from .conftest import cap_join, snapshot_at_done, trace_text, view

STAGES = ["ingest", "account", "verification"]


def _assert_frozen(rig, run, snap, real_join, agent):
    real_join(timeout=6)
    assert not agent._thread.is_alive()
    assert "view" in snap, "run.done was never set"
    assert view(run) == snap["view"], "the run changed after run.done was set"
    done = rig.done_json(run)
    assert done == snap["view"]["detail"], "done file differs from the run at done time"
    assert trace_text(rig, run) == snap["trace"], "trace records changed after run.done was set"
    records = rig.trace_records(run)
    assert len(records) == 1
    assert records[0]["state"] == done["state"]
    assert records[0]["finish_reason"] == done["finish_reason"]
    assert len(rig.replaced) == 1, rig.replaced


@pytest.mark.parametrize("stage", STAGES)
def test_worker_inside_a_stage_cannot_change_the_run_after_done(rig, monkeypatch, stage_hold, stage):  # noqa: F811
    hold = stage_hold(stage)
    agent = rig.agent()
    run = rig.submit(agent)
    snap = snapshot_at_done(rig, run)
    assert rig.started.wait(5)
    rig.release.set()
    assert hold.entered.wait(5), f"worker never reached {stage}"
    real_join = cap_join(monkeypatch, agent)
    agent.close()
    assert run.done.is_set()
    hold.proceed.set()
    _assert_frozen(rig, run, snap, real_join, agent)
    assert json.loads(json.dumps(rig.done_json(run)["state"])) == "cancelled"
    assert rig.done_json(run)["finish_reason"] is not None


def test_cooperating_worker_finishes_the_run_with_its_final_usage(rig, monkeypatch):
    """close waits for a worker that exits after the kill; the killed attempt's tokens count."""
    from subagent.runs import Agent

    real_account = Agent._account
    waited = threading.Event()

    def account(self, run, meter):
        if threading.current_thread() is not threading.main_thread():
            rig.done_seen.wait(1.0)  # an early done would be announced before this accounting
            waited.set()
        return real_account(self, run, meter)

    monkeypatch.setattr(Agent, "_account", account)
    agent = rig.agent()
    run = rig.submit(agent)
    assert rig.started.wait(5)
    agent.close()
    agent._thread.join(timeout=6)
    assert waited.is_set()
    assert run.done.is_set()
    done = rig.done_json(run)
    assert done["state"] == "cancelled"
    assert done["finish_reason"] is not None
    assert done["usage"]["output"] >= 1, done["usage"]
    assert done["usage"] == run.usage.as_dict()
    records = rig.trace_records(run)
    assert len(records) == 1
    assert records[0]["state"] == "cancelled"
    assert rig.done_files_written_before_done(run)
    assert len(rig.replaced) == 1


def test_stuck_worker_waking_later_changes_nothing(rig, monkeypatch):
    rig.stuck = True
    agent = rig.agent()
    run = rig.submit(agent)
    snap = snapshot_at_done(rig, run)
    assert rig.started.wait(5)
    real_join = cap_join(monkeypatch, agent)
    agent.close()
    assert run.done.is_set()
    done = rig.done_json(run)
    assert done["state"] == "cancelled"
    assert done["finish_reason"] is not None
    assert rig.done_files_written_before_done(run)
    rig.release.set()  # the stuck worker wakes, ingests, accounts and tries to finish
    _assert_frozen(rig, run, snap, real_join, agent)
    assert rig.violations == []
    assert run.state == "cancelled"
