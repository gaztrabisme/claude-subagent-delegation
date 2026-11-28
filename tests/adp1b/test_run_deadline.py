"""ADP-1b: a run is stopped within `run_timeout` plus a small bound, whatever its child or its
relay upstream is doing.

Cause under test: the only thing that enforces `run_timeout` is the reaper thread
(`Registry._reap_loop`), and its interval is `max(1, min(30, min(idle_timeout) / 4))`. With the
default `idle_timeout` of 900 s the reaper wakes every 30 s, so a hung run is ended up to 30 s
late, and a child that survives `end_run`'s kill (finish_stuck=False) is finished one pass
later, up to 60 s late. The run deadline is not the reaper's cadence to set.

Offline: fake upstream on loopback, in-process children. `run_timeout` is 2 s and `idle_timeout`
stays at its default (900 s), as on the owner's lanes."""

from __future__ import annotations

import threading
import time

import pytest

from subagent import adapter
from subagent.runs import CANCELLED, FAILED

from ..adp1._support import FakeUpstream, HttpChild, make_registry, omlx_provider

RUN_TIMEOUT = 2.0
BOUND = 5.0  # run_timeout + 5 s


@pytest.fixture(autouse=True)
def _clean_relays():
    adapter.shutdown()
    yield
    adapter.shutdown()


class StubbornChild:
    """Hangs after its first event and ignores kill(): its stream never ends by itself."""

    def __init__(self, argv, env):
        self.argv = argv
        self.env = env
        self.killed = False
        self._gate = threading.Event()

    def events(self):
        yield {"type": "system", "subtype": "init", "session_id": "sess-1"}
        self._gate.wait(timeout=40)

    def kill(self) -> None:
        self.killed = True  # honours nothing: the stream keeps blocking


def _stop(run, started: float) -> float:
    run.done.wait(RUN_TIMEOUT + BOUND + 3)
    return time.monotonic() - started


@pytest.mark.parametrize("adapter_name", ["strip_sampling", None],
                         ids=["through-the-strip_sampling-relay", "direct-to-upstream"])
def test_a_run_waiting_on_a_silent_upstream_ends_at_its_deadline(
        tmp_path, monkeypatch, adapter_name):
    with FakeUpstream(["reply", "silent"]) as up:
        providers = omlx_provider(up.url, run_timeout=RUN_TIMEOUT)
        if adapter_name is None:
            providers["omlx"].pop("adapter")
        reg = make_registry(tmp_path, monkeypatch, lambda a, e: HttpChild(a, e, requests=2),
                            providers, start_reaper=True, run_timeout=RUN_TIMEOUT)
        try:
            agent = reg.create_agent("t", tmp_path, "omlx")
            started = time.monotonic()
            run = agent.delegate("work", "true")
            elapsed = _stop(run, started)
            assert run.done.is_set(), f"run still {run.state} after {elapsed:.1f}s"
            assert elapsed <= RUN_TIMEOUT + BOUND, (
                f"run ended {elapsed - RUN_TIMEOUT:.1f}s after its {RUN_TIMEOUT}s deadline")
            assert run.state in (FAILED, CANCELLED)
        finally:
            reg.shutdown()


def test_a_run_whose_child_ignores_the_kill_still_ends_near_its_deadline(
        tmp_path, monkeypatch):
    providers = omlx_provider("http://127.0.0.1:9", run_timeout=RUN_TIMEOUT)
    providers["omlx"].pop("adapter")
    reg = make_registry(tmp_path, monkeypatch, StubbornChild, providers,
                        start_reaper=True, run_timeout=RUN_TIMEOUT)
    try:
        agent = reg.create_agent("t", tmp_path, "omlx")
        started = time.monotonic()
        run = agent.delegate("work", "true")
        # end_run waits 2 s for the kill, then the run is finished from this side.
        limit = RUN_TIMEOUT + 2.0 + BOUND
        run.done.wait(limit + 3)
        elapsed = time.monotonic() - started
        assert run.done.is_set(), f"run still {run.state} after {elapsed:.1f}s"
        assert elapsed <= limit, (
            f"run ended {elapsed - RUN_TIMEOUT:.1f}s after its {RUN_TIMEOUT}s deadline")
    finally:
        reg.shutdown()


def test_guard_the_run_is_not_cut_short_of_its_deadline(tmp_path, monkeypatch):
    # Green today: a child that finishes in 1 s under a 2 s limit completes normally.
    with FakeUpstream() as up:
        reg = make_registry(tmp_path, monkeypatch, lambda a, e: HttpChild(a, e, requests=1),
                            omlx_provider(up.url, run_timeout=RUN_TIMEOUT),
                            start_reaper=True, run_timeout=RUN_TIMEOUT)
        try:
            run = reg.create_agent("t", tmp_path, "omlx").delegate("work", "true")
            assert run.done.wait(10)
            assert run.state == "completed", (run.state, run.error)
        finally:
            reg.shutdown()
