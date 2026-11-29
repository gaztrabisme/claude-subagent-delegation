"""D3: activity_count / last_activity must be live while a run is working.

Unfixed behaviour: `_collect` buffers events and `_ingest` (which calls
`run.note`) only runs after the child exits, so a working run reports 0 / None.
"""

from __future__ import annotations

import threading
import time
from pathlib import Path
from typing import Any

import pytest

from subagent.runs import Registry
from tests.conftest import make_settings
from tests.test_runs import FakeProcess, _result


class GatedProcess:
    """Yields `head` immediately, blocks until `release` is set, then yields `tail`."""

    def __init__(self, head, tail, release: threading.Event, argv, env):
        self.argv, self.env = argv, env
        self._head, self._tail, self._release = head, tail, release
        self.killed = False

    def events(self):
        yield from self._head
        self._release.wait(timeout=15)
        yield from self._tail

    def kill(self):
        self.killed = True
        self._release.set()


def _assistant_tool(name="Bash"):
    return {"type": "assistant", "session_id": "s1", "message": {"content": [
        {"type": "text", "text": "working on it"},
        {"type": "tool_use", "id": "t1", "name": name, "input": {"command": "true"}},
    ]}}


HEAD = [
    {"type": "system", "subtype": "init", "session_id": "s1"},
    _assistant_tool(),
]
STREAM = {"type": "stream_event", "event": {"type": "content_block_delta"}}
TAIL = [
    {"type": "assistant", "session_id": "s1",
     "message": {"content": [{"type": "text", "text": "all done"}]}},
    {"type": "result", "subtype": "success", "is_error": False, "result": "all done",
     "session_id": "s1", "usage": {"input_tokens": 1, "output_tokens": 1}, "num_turns": 1},
]


def _registry(tmp_path, monkeypatch, factory, **kw):
    settings = make_settings(tmp_path, idle_timeout=3600, run_timeout=30, **kw)
    monkeypatch.setattr("subagent.providers.claude._spawn_claude", factory)
    return Registry(settings, start_reaper=False)


def _until(pred, timeout=5.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if pred():
            return True
        time.sleep(0.02)
    return pred()


def _run_gated(tmp_path, monkeypatch, head):
    release = threading.Event()

    def spawn(argv, env, cwd):
        return GatedProcess(head, TAIL, release, argv, env)

    reg = _registry(tmp_path, monkeypatch, spawn)
    agent = reg.create_agent("t", tmp_path, "glm-5.3[1m]")
    run = agent.submit("do it", verification="true")
    return reg, run, release


def _finished_snapshot(tmp_path, monkeypatch, events):
    def spawn(argv, env, cwd):
        return FakeProcess(events, argv, env)

    reg = _registry(tmp_path, monkeypatch, spawn)
    try:
        agent = reg.create_agent("t", tmp_path, "glm-5.3[1m]")
        run = agent.submit("do it", verification="true")
        assert run.done.wait(10)
        return run.event_count, list(run.transcript), run.summary()
    finally:
        reg.shutdown()


def test_activity_is_visible_while_child_is_still_running(tmp_path, monkeypatch):
    reg, run, release = _run_gated(tmp_path, monkeypatch, HEAD)
    try:
        assert _until(lambda: run.event_count > 0), "no live activity before process exit"
        assert not run.done.is_set()
        assert run.transcript[-1] in ("tool_use: Bash", "assistant: working on it")
        d = run.summary()
        assert d["activity_count"] > 0
        assert d["last_activity"] == run.transcript[-1]
        assert d["last_activity"] is not None
        release.set()
        assert run.done.wait(10)
    finally:
        release.set()
        reg.shutdown()


def test_stream_events_are_not_counted_live(tmp_path, monkeypatch):
    # Only partial messages emitted so far: still no activity.
    reg, run, release = _run_gated(tmp_path, monkeypatch, [STREAM, STREAM, STREAM])
    try:
        time.sleep(0.5)
        assert not run.done.is_set()
        assert run.event_count == 0
        assert run.summary()["last_activity"] is None
        release.set()
        assert run.done.wait(10)
    finally:
        release.set()
        reg.shutdown()


def test_stream_events_do_not_change_final_activity(tmp_path, monkeypatch):
    base = HEAD + TAIL
    with_stream = [HEAD[0], STREAM, HEAD[1], STREAM, STREAM, *TAIL[:1], STREAM, TAIL[1]]
    (tmp_path / "a").mkdir()
    (tmp_path / "b").mkdir()
    n1, t1, _ = _finished_snapshot(tmp_path / "a", monkeypatch, base)
    n2, t2, _ = _finished_snapshot(tmp_path / "b", monkeypatch, with_stream)
    assert (n1, t1) == (n2, t2)


def test_no_double_counting_after_finish(tmp_path, monkeypatch):
    # Pinned from the unfixed code: init, tool_use + text of the first assistant
    # message, the closing assistant text, the result note. Live recording must not add them twice.
    release = threading.Event()

    def spawn(argv, env, cwd):
        return GatedProcess(HEAD, TAIL, release, argv, env)

    reg = _registry(tmp_path, monkeypatch, spawn)
    try:
        agent = reg.create_agent("t", tmp_path, "glm-5.3[1m]")
        run = agent.submit("do it", verification="true")
        _until(lambda: run.event_count > 0)
        release.set()
        assert run.done.wait(10)
        d = run.summary()
    finally:
        release.set()
        reg.shutdown()
    pinned_count, pinned_transcript = PINNED
    assert run.event_count == pinned_count
    assert list(run.transcript) == pinned_transcript
    assert d["activity_count"] == pinned_count
    assert d["last_activity"] == pinned_transcript[-1]


# Pinned from the unfixed code (see commit message): scenario HEAD + TAIL.
PINNED = (5, [
    "system/init",
    "tool_use: Bash",
    "assistant: working on it",
    "assistant: all done",
    "result",
])


def test_retried_run_keeps_terminal_note_and_never_undercounts(tmp_path, monkeypatch):
    # Choice: on the rate_limited retry path the first attempt's events may be
    # recorded live (so totals can exceed the unfixed count); we require only
    # final count >= unfixed count and that the transcript ends with the
    # terminal note of the surviving attempt.
    calls = []
    first = [
        {"type": "system", "subtype": "init", "session_id": "s1"},
        _assistant_tool(),
        {"type": "result", "subtype": "error", "is_error": True, "result": "429",
         "error": "rate limited", "error_kind": "rate_limited", "session_id": "s1",
         "usage": {"input_tokens": 1, "output_tokens": 1}},
    ]

    def spawn(argv, env, cwd):
        calls.append(1)
        return FakeProcess(first if len(calls) == 1 else HEAD + TAIL, argv, env)

    reg = _registry(tmp_path, monkeypatch, spawn,
                    rate_limit_retries=1, rate_limit_backoff=0.01)
    try:
        agent = reg.create_agent("t", tmp_path, "glm-5.3[1m]")
        run = agent.submit("do it", verification="true")
        assert run.done.wait(15)
    finally:
        reg.shutdown()
    assert len(calls) == 2
    assert run.event_count >= PINNED[0]
    assert run.transcript[-1] == PINNED[1][-1]
