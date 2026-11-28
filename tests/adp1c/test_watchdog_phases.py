"""ADP-1 round 2 (Fable review B1, R4): the working-run silence watchdog counts silence only
while a child is running, and only on a monotonic clock.

`idle_timeout` is 1 s throughout and the reaper runs. Offline: in-process children."""

from __future__ import annotations

import time

from subagent.runs import COMPLETED, WORKING

from ._support import (
    IDLE,
    ScriptedClaude,
    assistant_text,
    claude_registry,
    init,
    rate_limited,
    success,
    workspace,
)


def _quick(delay_before_first: float = 0.0):
    return lambda argv, env: ScriptedClaude(
        argv, env, [(delay_before_first, init()), (0, assistant_text()), (0, success())])


def _slow_verification(monkeypatch, passed: bool, seconds: float = 3.0):
    """Replace the verification runner by one that takes `seconds` (> idle_timeout)."""
    from subagent import runs
    from subagent.verify import VerificationResult

    def slow(command, workspace, settings, **_kw):
        time.sleep(seconds)
        return VerificationResult(command=command, passed=passed, reason="" if passed else "failed",
                                  exit_code=0 if passed else 1, output="", counts=None,
                                  duration_seconds=seconds, sandboxed=False)

    monkeypatch.setattr(runs, "run_verification", slow)


def _not_idle(run):
    text = f"{run.finish_reason} {run.error} {run.trip}".lower()
    assert "run_idle" not in text and "run idle" not in text, text


# --- B1: no child, no silence ------------------------------------------------------------

def test_slow_passing_verification_after_the_child_ended_completes(tmp_path, monkeypatch):
    _slow_verification(monkeypatch, passed=True)
    reg = claude_registry(tmp_path, monkeypatch, [_quick()])
    try:
        agent = reg.create_agent("t", workspace(tmp_path), "glm")
        run = agent.delegate("work", "true")  # verification takes 3 s > idle_timeout
        assert run.done.wait(20), f"run did not finish: {run.state} {run.error}"
        _not_idle(run)
        assert run.state == COMPLETED, (run.state, run.error, run.verification)
    finally:
        reg.shutdown()


def test_slow_failing_verification_keeps_its_real_verdict(tmp_path, monkeypatch):
    _slow_verification(monkeypatch, passed=False)
    reg = claude_registry(tmp_path, monkeypatch, [_quick()])
    try:
        agent = reg.create_agent("t", workspace(tmp_path), "glm")
        run = agent.delegate("work", "true")
        assert run.done.wait(20), f"run did not finish: {run.state} {run.error}"
        _not_idle(run)
        assert run.state != WORKING
        assert run.state != COMPLETED, "a failing verification must not read as completed"
    finally:
        reg.shutdown()


def test_silence_during_a_rate_limit_backoff_does_not_count(tmp_path, monkeypatch):
    # The first child ends rate-limited; the server sleeps 3 s (> idle_timeout) before the
    # retry. No child exists in that gap.
    first = lambda argv, env: ScriptedClaude(argv, env, [(0, init()), (0, rate_limited())])  # noqa: E731
    reg = claude_registry(tmp_path, monkeypatch, [first, _quick()],
                          rate_limit_backoff=3.0, rate_limit_retries=2)
    try:
        agent = reg.create_agent("t", workspace(tmp_path), "glm")
        run = agent.delegate("work", "true")
        assert run.done.wait(25), f"run did not finish: {run.state} {run.error}"
        _not_idle(run)
        assert len(reg.spawned) == 2, "the retry should have started a second child"
        assert run.state == COMPLETED, (run.state, run.error)
    finally:
        reg.shutdown()


def test_a_retry_child_is_measured_from_its_own_spawn(tmp_path, monkeypatch):
    # After a 3 s backoff the second child needs 0.6 s before its first event. The silence of
    # the backoff must not be charged to it: last_activity is stamped at spawn.
    first = lambda argv, env: ScriptedClaude(argv, env, [(0, init()), (0, rate_limited())])  # noqa: E731
    reg = claude_registry(tmp_path, monkeypatch, [first, _quick(0.6)],
                          rate_limit_backoff=3.0, rate_limit_retries=2)
    try:
        agent = reg.create_agent("t", workspace(tmp_path), "glm")
        run = agent.delegate("work", "true")
        assert run.done.wait(25), f"run did not finish: {run.state} {run.error}"
        _not_idle(run)
        assert run.state == COMPLETED, (run.state, run.error)
    finally:
        reg.shutdown()


def test_last_activity_is_stamped_when_a_retry_child_is_spawned(tmp_path, monkeypatch):
    # Probe from inside the second child, 0.3 s after its spawn and before any event of its own:
    # the agent's last_activity must date from that spawn, not from the first attempt's end
    # before the 3 s backoff.
    seen: list[float] = []
    box: dict = {}
    first = lambda argv, env: ScriptedClaude(argv, env, [(0, init()), (0, rate_limited())])  # noqa: E731

    def second(argv, env):
        def probe():
            time.sleep(0.3)
            seen.append(time.time() - box["agent"].last_activity)
        return ScriptedClaude(argv, env, [(0, init()), (0, assistant_text()), (0, success())],
                              probe=probe)

    reg = claude_registry(tmp_path, monkeypatch, [first, second],
                          rate_limit_backoff=3.0, rate_limit_retries=2)
    try:
        agent = box["agent"] = reg.create_agent("t", workspace(tmp_path), "glm")
        run = agent.delegate("work", "true")
        assert run.done.wait(25)
        assert seen, "the retry child never started"
        assert seen[0] < IDLE, f"last_activity was {seen[0]:.1f}s old 0.3s after the spawn"
    finally:
        reg.shutdown()


# --- R4: a host sleep is not silence --------------------------------------------------------

def test_a_wall_clock_jump_longer_than_idle_timeout_does_not_stop_a_working_run(
        tmp_path, monkeypatch):
    """Host sleep: wall-clock `time.time` jumps 100 s, `time.monotonic` does not. With
    idle_timeout 3 s, the reaper passes in the 2 s after the jump (awake time well under the
    timeout) must leave a working run with no open tool alone."""
    real_time = time.time
    offset = [0.0]
    monkeypatch.setattr(time, "time", lambda: real_time() + offset[0])
    reg = claude_registry(tmp_path, monkeypatch,
                          [lambda argv, env: ScriptedClaude(argv, env, [(0, init())], hang=True)],
                          run_timeout=600.0, idle=3.0)
    try:
        agent = reg.create_agent("t", workspace(tmp_path), "glm")
        run = agent.delegate("work", "true")
        end = time.monotonic() + 5
        while not reg.spawned and time.monotonic() < end:
            time.sleep(0.01)
        assert reg.spawned
        time.sleep(0.3)
        offset[0] += 100.0  # the Mac slept for 100 s
        time.sleep(2.0)  # at least one reaper pass; awake silence is only about 2.3 s of 3
        assert not run.done.is_set(), (
            f"run stopped after a host sleep: {run.state} {run.finish_reason} {run.error}")
        _not_idle(run)
    finally:
        reg.shutdown()
