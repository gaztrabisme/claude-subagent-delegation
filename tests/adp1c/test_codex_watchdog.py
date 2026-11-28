"""ADP-1 round 2 (Fable review B2): the watchdog on the real codex `Translator`.

The translator drops `item.started` and emits a tool call only at `item.completed`, as a
`tool_use` block with no id and no `tool_result`. Required: either the codex driver declares
that its stream does not bracket tool calls and the watchdog is skipped, or tool start and
result are bracketed by item id. The tests accept either; they fix only the outcome.

`idle_timeout` is 1 s and the reaper runs. Offline: in-process children fed raw codex JSONL."""

from __future__ import annotations

import time

from subagent.runs import COMPLETED, WORKING

from ._support import (
    ScriptedClaude,
    ScriptedCodex,
    assistant_text,
    claude_registry,
    codex_events,
    codex_registry,
    init,
    workspace,
)


def _not_idle(run):
    text = f"{run.finish_reason} {run.error} {run.trip}".lower()
    assert "run_idle" not in text and "run idle" not in text, text


def _run_codex(tmp_path, monkeypatch, script, *, hang=False, run_timeout=30.0, wait=25.0):
    reg = codex_registry(tmp_path, monkeypatch, lambda: ScriptedCodex(script, hang=hang),
                         run_timeout=run_timeout)
    try:
        agent = reg.create_agent("c", workspace(tmp_path), provider="codex")
        assert agent.wait_ready(5) is None
        started = time.monotonic()
        run = agent.submit("do it", verification="true")
        run.done.wait(wait)
        return reg, run, time.monotonic() - started
    except BaseException:
        reg.shutdown()
        raise


def test_a_codex_command_silent_longer_than_idle_timeout_completes(
        fake_codex, tmp_path, monkeypatch):
    reg, run, _ = _run_codex(tmp_path, monkeypatch, codex_events(command_pause=2.6))
    try:
        assert run.done.is_set(), f"run did not finish: {run.state} {run.error}"
        _not_idle(run)
        assert run.state == COMPLETED, (run.state, run.error)
    finally:
        reg.shutdown()


def test_a_codex_reasoning_turn_silent_longer_than_idle_timeout_completes(
        fake_codex, tmp_path, monkeypatch):
    reg, run, _ = _run_codex(
        tmp_path, monkeypatch, codex_events(tool="reasoning", command_pause=2.6))
    try:
        assert run.done.is_set(), f"run did not finish: {run.state} {run.error}"
        _not_idle(run)
        assert run.state == COMPLETED, (run.state, run.error)
    finally:
        reg.shutdown()


def test_a_codex_run_that_really_hangs_is_bounded_by_its_deadline(
        fake_codex, tmp_path, monkeypatch):
    # After one completed command (an id-less tool_use) the child hangs. Either the watchdog is
    # skipped for codex (run_timeout ends it) or it still sees the silence (idle ends it).
    reg, run, elapsed = _run_codex(
        tmp_path, monkeypatch, codex_events(finish=False), hang=True, run_timeout=6.0, wait=14)
    try:
        assert run.done.is_set(), f"hung codex run still {run.state} after {elapsed:.1f}s"
        assert run.state != COMPLETED
        assert elapsed <= 6.0 + 5.0, f"ended {elapsed - 6.0:.1f}s after its deadline"
    finally:
        reg.shutdown()


def test_guard_a_quick_codex_run_still_completes(fake_codex, tmp_path, monkeypatch):
    reg, run, _ = _run_codex(tmp_path, monkeypatch, codex_events())
    try:
        assert run.state == COMPLETED, (run.state, run.error)
    finally:
        reg.shutdown()


def test_an_id_less_tool_use_does_not_switch_the_watchdog_off(tmp_path, monkeypatch):
    # The shape the codex translator emits, on a driver that does bracket tools (claude): a
    # tool_use with no id, then a hung child. It can never be closed, so it must not exempt the
    # run from the watchdog; the run is stopped as idle long before run_timeout.
    tool = {"type": "assistant",
            "message": {"content": [{"type": "tool_use", "name": "Bash", "input": {"command": "x"}}]}}
    reg = claude_registry(
        tmp_path, monkeypatch,
        [lambda argv, env: ScriptedClaude(argv, env, [(0, init()), (0, assistant_text("a")),
                                                      (0, tool)], hang=True)],
        run_timeout=60.0)
    try:
        agent = reg.create_agent("t", workspace(tmp_path), "glm")
        started = time.monotonic()
        run = agent.delegate("work", "true")
        stopped = run.done.wait(10)
        assert stopped, (f"hung run with an id-less tool_use still {run.state} after "
                         f"{time.monotonic() - started:.1f}s (idle_timeout 1 s)")
        assert run.state != WORKING
    finally:
        reg.shutdown()
