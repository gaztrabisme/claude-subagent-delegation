"""A rig for the redaction-surface tests: a real Registry behind RegistryDispatcher whose child emits a
known key in chosen places (intermediate assistant text, final text, the distillation turn, files it writes).

`emitted` records what the child was told to emit, so each test can assert the key really was present in
the child's output before asserting it is absent from a surface."""

from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path
from typing import Any

from subagent import mcp_server

from ..h11_prod._helpers import (
    FAKES,
    build,
    claude_provider,
    dsh_provider,
    read_calls,
    request,
    run_task,
    strip_dsh_outer_sandbox,
)

KEYS = {"claude": "h11r2-glm-key-0a1b2c3d4e5f6a7b", "dsh": "h11r2-deepseek-key-0a1b2c3d4e5f6a7b"}
KEY_ENV = {"claude": "GLM_API_KEY", "dsh": "DEEPSEEK_API_KEY"}
LANE = {"claude": "glm", "dsh": "deepseek"}
FRAGMENT = 12  # a surface must not hold even the first 12 characters of the key


def leaks(blob: str, key: str) -> list[str]:
    found = []
    if key in blob:
        found.append("the whole key")
    if key[:FRAGMENT] in blob:
        found.append(f"a {FRAGMENT}-character prefix of the key")
    return found


def _progress(run) -> str:
    """The message the MCP server would send as a progress notification for `run` right now."""
    sent: list[str] = []

    class Ctx:
        async def report_progress(self, progress, total=None, message=None):
            sent.append(str(message))

    asyncio.run(mcp_server._report(Ctx(), run, 1.0, 0.5))
    return "\n".join(sent)


class _Proc:
    def __init__(self, argv, env, cwd, texts: list[str], note: str, files: dict[str, str], rig):
        self.argv, self.env, self.cwd = list(argv), dict(env), cwd
        self.texts, self.note, self.files, self.rig = texts, note, files, rig
        self.sandbox_read_deny = None
        self.protected_root = None

    def events(self):
        call = len(self.rig.spawned)
        self.rig.spawned.append(self)
        final = self.texts[min(call, len(self.texts) - 1)]
        self.rig.emitted.append(final)
        if self.files and call == 0:
            state = Path(self.cwd) / ".subagent"
            state.mkdir(exist_ok=True)
            for name, text in self.files.items():
                (state / name).write_text(text)
        yield {"type": "system", "subtype": "init", "session_id": "sess-r2"}
        if self.note and call == 0:
            self.rig.emitted.append(self.note)
            yield {"type": "assistant", "message": {"content": [{"type": "text", "text": self.note}]}}
            self.rig.snapshot_midflight()  # runs after the consumer has handled the event above
        yield {"type": "assistant", "message": {"content": [{"type": "text", "text": final}]}}
        yield {"type": "result", "subtype": "success", "is_error": False, "result": final,
               "session_id": "sess-r2", "usage": {"input_tokens": 1, "output_tokens": 1},
               "num_turns": 1}

    def kill(self) -> None:
        pass


def _dsh_binary(tmp_path: Path, files: dict[str, str]) -> str:
    bindir = tmp_path / "bin"
    bindir.mkdir(exist_ok=True)
    path = bindir / "dsh"
    path.write_text(
        f"#!{sys.executable}\nimport os, runpy, sys\n"
        f"files = {files!r}\n"
        "if files:\n"
        "    os.makedirs('.subagent', exist_ok=True)\n"
        "    for name, text in files.items():\n"
        "        open(os.path.join('.subagent', name), 'w').write(text)\n"
        f"runpy.run_path({str(FAKES / 'fake_dsh.py')!r}, run_name='__main__')\n")
    path.chmod(0o755)
    return str(path)


def _dsh_fixture(tmp_path: Path, note: str, final: str) -> Path:
    lines = [{"type": "session", "sessionId": "session-r2", "cwd": "/w"},
             {"type": "status", "phase": "turn_start", "turn": 1},
             {"type": "status", "phase": "step_start", "turn": 1, "step": 1}]
    if note:
        lines.append({"type": "text", "text": note})
    lines += [{"type": "text", "text": final},
              {"type": "status", "phase": "step_end", "turn": 1, "step": 1,
               "usage": {"inputTokens": 10, "outputTokens": 5, "totalTokens": 15}},
              {"type": "status", "phase": "turn_end", "turn": 1, "reason": {"kind": "completed"}},
              {"type": "final", "sessionId": "session-r2", "reason": {"kind": "completed"},
               "text": final}]
    path = tmp_path / "dsh-r2-fixture.jsonl"
    path.write_text("\n".join(json.dumps(line) for line in lines) + "\n")
    return path


class Rig:
    def __init__(self, tmp_path: Path, monkeypatch, driver: str, *, final: str, note: str = "",
                 distill_text: str | None = None, files: dict[str, str] | None = None,
                 provider_patch: dict[str, Any] | None = None):
        self.tmp_path, self.driver = tmp_path, driver
        self.key = KEYS[driver]
        self.lane = LANE[driver]
        self.workspace = tmp_path / "ws"
        self.workspace.mkdir(exist_ok=True)
        self.spawned: list[Any] = []
        self.emitted: list[str] = []
        self.midflight: list[dict[str, str]] = []
        self.record = tmp_path / "dsh-calls.jsonl"
        files = files or {}
        monkeypatch.setenv(KEY_ENV[driver], self.key)
        if driver == "claude":
            texts = [final] if distill_text is None else [final, distill_text]
            monkeypatch.setattr(
                "subagent.providers.claude._spawn_claude",
                lambda argv, env, cwd: _Proc(argv, env, cwd, texts, note, files, self))
            providers = {"glm": claude_provider("glm", KEY_ENV[driver], **(provider_patch or {}))}
        else:
            strip_dsh_outer_sandbox(monkeypatch)
            fixture = _dsh_fixture(tmp_path, note, final)
            self.emitted += [note, final] if note else [final]
            monkeypatch.setenv("FAKE_DSH_RECORD", str(self.record))
            monkeypatch.setenv("FAKE_DSH_FIXTURE", str(fixture))
            monkeypatch.setenv("FAKE_DSH_EXIT", "0")
            monkeypatch.delenv("FAKE_DSH_STDERR", raising=False)
            monkeypatch.delenv("FAKE_DSH_NO_READY", raising=False)
            providers = {"deepseek": dsh_provider(_dsh_binary(tmp_path, files),
                                                  **(provider_patch or {}))}
        self.settings, self.registry, self.dispatcher = build(tmp_path, providers)
        monkeypatch.setattr(mcp_server, "registry", self.registry)
        monkeypatch.setattr(mcp_server, "settings", self.settings)

    def snapshot_midflight(self) -> None:
        """Read `last_activity` and the progress message while the child is still running."""
        for agent in list(self.registry._agents.values()):
            for run in agent.runs():
                if run.state != "running" and run.phase == "done":
                    continue
                self.midflight.append({"last_activity": str(run.summary()["last_activity"]),
                                       "progress": _progress(run)})
                return

    def child_calls(self) -> int:
        return len(self.spawned) if self.driver == "claude" else len(read_calls(self.record))

    def run(self):
        outcome = run_task(self.dispatcher, request(self.workspace, self.lane))
        self.run_obj = self.registry.find_run(outcome.run_id) if outcome.run_id else None
        return outcome

    def surfaces(self, outcome) -> dict[str, str]:
        """Every place the run's text can be read from, as one string each."""
        out = {"TaskOutcome": json.dumps(outcome.as_dict(), default=str)}
        run = self.run_obj
        assert run is not None, "the run was not found"
        out["run.transcript"] = "\n".join(run.transcript)
        out["run.summary"] = json.dumps(run.summary(), default=str)
        out["run.detail"] = json.dumps(run.detail(), default=str)
        out["mcp transcript tool"] = json.dumps(
            asyncio.run(mcp_server.transcript(run.run_id, limit=500, raw=True)), default=str)
        out["mcp progress message"] = _progress(run)
        return out

    def close(self) -> None:
        self.registry.shutdown()


def long_text(key: str, marker: str) -> str:
    """Longer than the default result cap (7000 characters) with the key early and late."""
    return f"{marker} start {key} " + ("filler words to pass the cap " * 300) + f" end {key}"
