"""AWAIT-DONE-CLOSE: a run finished by Agent.close() has a complete, matching outcome."""

from __future__ import annotations


def _check(rig, run):
    assert run.done.is_set()
    path = rig.h.done_path(run.run_id)
    assert path.exists(), f"no done file for {run.run_id}"
    done = rig.done_json(run)
    assert done["state"] == "cancelled"
    assert done["finish_reason"] is not None
    records = rig.trace_records(run)
    assert len(records) == 1, records
    assert records[0]["state"] == "cancelled"
    assert done["finish_reason"] == records[0]["finish_reason"]
    assert rig.done_files_written_before_done(run), "run.done was set before the done file existed"


def test_close_of_a_working_run(rig):
    agent = rig.agent()
    run = rig.submit(agent)
    assert rig.started.wait(5)
    agent.close()
    agent._thread.join(timeout=6)
    _check(rig, run)


def test_close_of_a_queued_run(rig):
    agent = rig.agent()
    first = rig.submit(agent)
    second = rig.submit(agent, "queued")
    assert rig.started.wait(5)
    agent.close()
    agent._thread.join(timeout=6)
    _check(rig, first)
    _check(rig, second)


def test_close_of_a_worker_stuck_past_the_join_timeout(rig, monkeypatch):
    rig.stuck = True
    agent = rig.agent()
    run = rig.submit(agent)
    assert rig.started.wait(5)
    real_join = agent._thread.join
    monkeypatch.setattr(agent._thread, "join", lambda timeout=None: real_join(min(timeout or 1, 0.5)))
    agent.close()
    assert run.done.is_set()
    assert rig.h.done_path(run.run_id).exists()
    done = rig.done_json(run)
    assert done["state"] == "cancelled"
    assert done["finish_reason"] is not None
    assert rig.done_files_written_before_done(run)
    for record in rig.trace_records(run):
        assert record["finish_reason"] == done["finish_reason"]
        assert record["state"] == done["state"]
    rig.release.set()
    real_join(timeout=6)


def test_no_finisher_changes_the_outcome_after_done_is_set(rig, monkeypatch):
    rig.stuck = True
    agent = rig.agent()
    run = rig.submit(agent)
    assert rig.started.wait(5)
    real_join = agent._thread.join
    monkeypatch.setattr(agent._thread, "join", lambda timeout=None: real_join(min(timeout or 1, 0.5)))
    agent.close()
    assert run.done.is_set()
    before = (run.state, run.error, run.finish_reason)
    rig.release.set()
    real_join(timeout=6)
    assert (run.state, run.error, run.finish_reason) == before
    assert rig.violations == []


def test_done_is_not_announced_while_a_finisher_is_still_writing_the_file(rig):
    rig.hold_write = True
    agent = rig.agent()
    run = rig.submit(agent)
    assert rig.started.wait(5)
    agent.close()
    agent._thread.join(timeout=6)
    assert run.done.is_set()
    assert rig.done_files_written_before_done(run), "run.done was set before the done file existed"
    assert rig.done_json(run)["finish_reason"] is not None
