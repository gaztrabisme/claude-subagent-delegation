"""Offline pieces for the ADP-1 round 2 tests: in-process children for the claude driver and for
the codex driver (raw codex JSONL through the real `Translator`), on a `Registry` with its
reaper running and a short `idle_timeout`. Nothing here starts a real CLI or reaches a network."""

from __future__ import annotations

import threading
from pathlib import Path
from typing import Any

from subagent.providers.codex import Translator
from subagent.runs import Registry

from ..conftest import default_providers, make_settings

IDLE = 1.0


class Gate:
    """A killable wait."""

    def __init__(self) -> None:
        self.killed = False
        self._gate = threading.Event()

    def pause(self, seconds: float) -> bool:
        """Wait `seconds`; False when the child was killed meanwhile."""
        self._gate.wait(timeout=seconds)
        return not self.killed

    def kill(self) -> None:
        self.killed = True
        self._gate.set()


class ScriptedClaude(Gate):
    """A claude-driver child: `script` is a list of (delay_seconds, event); `hang` keeps the
    child alive and silent after the last event until it is killed."""

    def __init__(self, argv, env, script: list[tuple[float, dict[str, Any]]], hang: bool = False,
                 probe=None):
        super().__init__()
        self.argv, self.env = argv, env
        self.script, self.hang = script, hang
        self.probe = probe  # called once, before the first event is waited for

    def events(self):
        if self.probe is not None:
            self.probe()
        for delay, event in self.script:
            if delay and not self.pause(delay):
                return
            if self.killed:
                return
            yield event
        if self.hang:
            self.pause(40)


class ScriptedCodex(Gate):
    """A codex child: raw codex JSONL events (with delays) go through the real Translator."""

    def __init__(self, script: list[tuple[float, dict[str, Any]]], hang: bool = False):
        super().__init__()
        self.script, self.hang = script, hang
        self.raw: list[dict[str, Any]] = []

    def refusal(self):
        return None

    def events(self):
        translator = Translator()
        for delay, raw in self.script:
            if delay and not self.pause(delay):
                return
            if self.killed:
                return
            self.raw.append(raw)
            yield from translator.feed(raw)
        if self.hang:
            self.pause(40)


def init(sid: str = "sess-1") -> dict[str, Any]:
    return {"type": "system", "subtype": "init", "session_id": sid}


def assistant_text(text: str = "done") -> dict[str, Any]:
    return {"type": "assistant", "message": {"content": [{"type": "text", "text": text}]}}


def success(sid: str = "sess-1") -> dict[str, Any]:
    return {"type": "result", "subtype": "success", "is_error": False, "result": "done",
            "session_id": sid, "usage": {"input_tokens": 1, "output_tokens": 1}, "num_turns": 1}


def rate_limited(sid: str = "sess-1") -> dict[str, Any]:
    return {"type": "result", "subtype": "error", "is_error": True, "result": "",
            "error": "rate limited", "error_kind": "rate_limited", "session_id": sid,
            "usage": {"input_tokens": 1, "output_tokens": 1}, "num_turns": 1}


def claude_registry(tmp_path: Path, monkeypatch, makers, *, run_timeout: float = 30.0,
                    idle: float = IDLE, **core: Any) -> Registry:
    """A claude-driver lane (no adapter) with idle_timeout IDLE; `makers[i](argv, env)` makes
    the i-th child (the last repeats). `reg.spawned` lists them."""
    providers = {"glm": {**default_providers()["glm"], "idle_timeout": idle,
                         "run_timeout": run_timeout}}
    settings = make_settings(tmp_path, providers=providers, run_timeout=run_timeout, **core)
    spawned: list[Any] = []

    def spawn(argv, env, cwd):
        maker = makers[len(spawned)] if len(spawned) < len(makers) else makers[-1]
        spawned.append(maker(argv, env))
        return spawned[-1]

    monkeypatch.setattr("subagent.providers.claude._spawn_claude", spawn)
    reg = Registry(settings, start_reaper=True)
    reg.spawned = spawned  # type: ignore[attr-defined]
    return reg


def codex_registry(tmp_path: Path, monkeypatch, make_child, *, run_timeout: float = 30.0) -> Registry:
    """The codex lane with idle_timeout IDLE; `make_child()` returns a ScriptedCodex.
    Needs the `fake_codex` fixture for the binary check at boot."""
    providers = {"codex": {**default_providers()["codex"], "idle_timeout": IDLE,
                           "run_timeout": run_timeout}}
    settings = make_settings(tmp_path, providers=providers, run_timeout=run_timeout,
                             supervisor="auto")
    spawned: list[Any] = []

    def spawn(argv, env, cwd, prompt):
        spawned.append(make_child())
        return spawned[-1]

    monkeypatch.setattr("subagent.providers.codex._spawn_codex", spawn)
    reg = Registry(settings, start_reaper=True)
    reg.spawned = spawned  # type: ignore[attr-defined]
    return reg


def workspace(tmp_path: Path) -> Path:
    ws = tmp_path / "ws"
    ws.mkdir(exist_ok=True)
    return ws


def codex_events(*, command_pause: float = 0.0, pre_pause: float = 0.0,
                 tool: str = "command", finish: bool = True) -> list[tuple[float, dict[str, Any]]]:
    """thread, turn, [pre_pause of silence], item.started, [command_pause], item.completed,
    agent message, turn.completed. `tool` is "command" or "reasoning"."""
    item_type = "command_execution" if tool == "command" else "reasoning"
    started = {"id": "item_1", "type": item_type}
    done = dict(started)
    if tool == "command":
        started.update(command="pytest -q", status="in_progress")
        done.update(command="pytest -q", status="completed", exit_code=0,
                    aggregated_output="ok")
    else:
        done.update(text="thinking")
    script: list[tuple[float, dict[str, Any]]] = [
        (0, {"type": "thread.started", "thread_id": "t-1"}),
        (0, {"type": "turn.started"}),
        (pre_pause, {"type": "item.started", "item": started}),
        (command_pause, {"type": "item.completed", "item": done}),
    ]
    if finish:
        script += [
            (0, {"type": "item.completed",
                 "item": {"id": "m", "type": "agent_message", "text": "done"}}),
            (0, {"type": "turn.completed", "usage": {}}),
        ]
    return script
