"""PMD-54: a run whose model upstream goes silent is stopped as idle within `idle_timeout`.

Cause under test: `Registry._reap_action` applies `idle_timeout` only to an agent with no
WORKING run (`not active and not agent.busy`), and nothing else in the claude driver measures
silence inside a run. A run is bounded only by `run_timeout`. So a child blocked on a request
the upstream never answers keeps its run WORKING until the run deadline, adapter or not.

Offline: fake upstream on loopback, in-process child that talks HTTP to the relay (or the
upstream) it was given. `idle_timeout` is 1 s, `run_timeout` 60 s. The reaper thread runs
(its interval is 1 s at this timeout)."""

from __future__ import annotations

import time

import pytest

from subagent import adapter
from subagent.runs import CANCELLED, COMPLETED, FAILED, WORKING

from ._support import FakeUpstream, HttpChild, make_registry, omlx_provider, wait_until

IDLE = 1.0
RUN_TIMEOUT = 60.0
# Silence of IDLE seconds, one reaper pass (1 s) and some scheduling slack.
STOP_WITHIN = 8.0


@pytest.fixture(autouse=True)
def _clean_relays():
    adapter.shutdown()
    yield
    adapter.shutdown()


def _registry(tmp_path, monkeypatch, upstream, *, requests=2, adapter_name="strip_sampling"):
    providers = omlx_provider(upstream.url, idle_timeout=IDLE, run_timeout=RUN_TIMEOUT)
    if adapter_name is None:
        providers["omlx"].pop("adapter")
    return make_registry(
        tmp_path, monkeypatch,
        lambda argv, env: HttpChild(argv, env, requests=requests),
        providers, start_reaper=True, run_timeout=RUN_TIMEOUT)


@pytest.mark.parametrize("adapter_name", ["strip_sampling", None],
                         ids=["through-the-strip_sampling-relay", "direct-to-upstream"])
def test_a_run_silent_after_one_reply_is_stopped_as_idle(tmp_path, monkeypatch, adapter_name):
    with FakeUpstream(["reply", "silent"]) as up:
        reg = _registry(tmp_path, monkeypatch, up, adapter_name=adapter_name)
        try:
            agent = reg.create_agent("t", tmp_path, "omlx")
            run = agent.delegate("work", "true")
            assert up.silent_started.wait(10), f"child never reached the silent step: {run.error}"
            silent_since = time.monotonic()
            stopped = run.done.wait(STOP_WITHIN)
            waited = time.monotonic() - silent_since
            assert stopped, (f"run still {run.state} {waited:.1f}s after the upstream went "
                             f"silent (idle_timeout {IDLE}s, run_timeout {RUN_TIMEOUT}s)")
            assert run.state in (FAILED, CANCELLED), run.state
            assert run.state != COMPLETED
            # It was the idle rule, not the run deadline.
            assert run.finished_at is not None and run.deadline is not None
            assert run.finished_at < run.deadline - 20
        finally:
            reg.shutdown()


def test_the_idle_stop_is_recorded_with_the_idle_kind(tmp_path, monkeypatch):
    with FakeUpstream(["reply", "silent"]) as up:
        reg = _registry(tmp_path, monkeypatch, up)
        try:
            agent = reg.create_agent("t", tmp_path, "omlx")
            run = agent.delegate("work", "true")
            assert up.silent_started.wait(10)
            assert wait_until(lambda: run.done.is_set(), STOP_WITHIN)
            text = f"{run.error or ''} {run.trip or ''}".lower()
            assert "idle" in text, f"stop reason does not name idleness: {run.error!r} {run.trip!r}"
        finally:
            reg.shutdown()


def test_guard_a_run_that_keeps_emitting_events_is_not_stopped(tmp_path, monkeypatch):
    # Green today; stops a fix from reaping a live run. 4 answers, each well inside IDLE.
    with FakeUpstream() as up:
        reg = _registry(tmp_path, monkeypatch, up, requests=4)
        try:
            agent = reg.create_agent("t", tmp_path, "omlx")
            run = agent.delegate("work", "true")
            assert run.done.wait(20), f"run did not finish: {run.state} {run.error}"
            assert run.state == COMPLETED, (run.state, run.error)
        finally:
            reg.shutdown()


def test_guard_a_reply_that_streams_slowly_through_the_relay_is_not_stopped(tmp_path, monkeypatch):
    # Green today. The child emits no event while a long answer streams in, but bytes are
    # arriving (one every 0.4 s for 3.2 s, longer than IDLE). A fix that counts only child
    # events as activity, and ignores bytes through the relay, would wrongly stop this run.
    with FakeUpstream(["reply", ("drip", 3.2, 0.4)]) as up:
        reg = _registry(tmp_path, monkeypatch, up)
        try:
            agent = reg.create_agent("t", tmp_path, "omlx")
            run = agent.delegate("work", "true")
            assert run.done.wait(20), f"run did not finish: {run.state} {run.error}"
            assert run.state == COMPLETED, (run.state, run.error)
            assert run.state != WORKING
        finally:
            reg.shutdown()
