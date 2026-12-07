"""Shared helpers for the H11-PROD tests: a real Registry behind RegistryDispatcher, with fake spawns.

Offline: no Temporal, no network, no real CLI. A spawn is recorded by a stand-in for the driver's
process factory (claude, antigravity) or by tests/fakes/fake_dsh.py (dsh)."""

from __future__ import annotations

import json
import sys
import threading
from collections.abc import Iterator
from pathlib import Path
from typing import Any

from subagent import config
from subagent.graph.dispatch import TaskOutcome, TaskRequest
from subagent.graph.registry_dispatcher import RegistryDispatcher
from subagent.lane_status import LaneStatusStore
from subagent.runs import Registry
from subagent.telemetry.trace import Trace

from ..conftest import TEST_CHILD_ENV_PASSTHROUGH, make_settings

FAKES = Path(__file__).resolve().parent.parent / "fakes"
FAKE_DSH = FAKES / "fake_dsh.py"
SRC_GRAPH = Path(__file__).resolve().parents[2] / "src" / "subagent" / "graph"

DSH_PASSTHROUGH = (*TEST_CHILD_ENV_PASSTHROUGH, "FAKE_DSH_RECORD", "FAKE_DSH_FIXTURE",
                   "FAKE_DSH_STDERR", "FAKE_DSH_EXIT", "FAKE_DSH_NO_READY")

class FakeProcess:
    """What a driver's process factory returns: records argv/env/cwd, replays one final text."""

    def __init__(self, argv, env, cwd, text: str):
        self.argv, self.env, self.cwd, self.text = list(argv), dict(env), cwd, text
        self.sandbox_read_deny = None
        self.protected_root = None

    def events(self) -> Iterator[dict[str, Any]]:
        yield {"type": "system", "subtype": "init", "session_id": "sess-1"}
        yield {"type": "assistant", "message": {"content": [{"type": "text", "text": self.text}]}}
        yield {"type": "result", "subtype": "success", "is_error": False, "result": self.text,
               "session_id": "sess-1", "usage": {"input_tokens": 1, "output_tokens": 1},
               "num_turns": 1}

    def kill(self) -> None:
        pass


def patch_spawns(monkeypatch, text: str = "done") -> list[FakeProcess]:
    """Replace the claude and antigravity process factories; return the list every spawn lands in."""
    spawned: list[FakeProcess] = []

    def claude(argv, env, cwd):
        spawned.append(FakeProcess(argv, env, cwd, text))
        return spawned[-1]

    def agy(argv, env, cwd, session):
        spawned.append(FakeProcess(argv, env, cwd, text))
        return spawned[-1]

    monkeypatch.setattr("subagent.providers.claude._spawn_claude", claude)
    monkeypatch.setattr("subagent.providers.antigravity._spawn_antigravity", agy)
    return spawned


def claude_provider(name: str = "glm", key_env: str = "GLM_API_KEY", **extra) -> dict[str, Any]:
    return {"driver": "claude", "base_url": "https://api.example.test/anthropic",
            "model": f"{name}-model", "api_key_env": key_env, "vendor": "zai", **extra}


def agy_provider(**extra) -> dict[str, Any]:
    return {"driver": "antigravity", "vendor": "gemini", "model": "gemini-test",
            "experimental": True, "binary": str(FAKES / "fake_agy.py"), **extra}


def dsh_provider(binary: str, **extra) -> dict[str, Any]:
    return {"driver": "dsh", "vendor": "deepseek", "binary": binary,
            "api_key_env": "DEEPSEEK_API_KEY", "experimental": True, **extra}


def stub_binary(tmp_path: Path, name: str, marker: Path) -> str:
    """An executable that writes `marker` when run: proof that a CLI was (not) started."""
    bindir = tmp_path / "bin"
    bindir.mkdir(exist_ok=True)
    path = bindir / name
    path.write_text(f"#!{sys.executable}\nimport pathlib, sys\n"
                    f"pathlib.Path({str(marker)!r}).write_text('started')\n"
                    "sys.exit(1 if '--version' not in sys.argv else 0)\n")
    path.chmod(0o755)
    return str(path)


def fake_dsh_binary(tmp_path: Path) -> str:
    bindir = tmp_path / "bin"
    bindir.mkdir(exist_ok=True)
    path = bindir / "dsh"
    path.write_text(f"#!{sys.executable}\n{FAKE_DSH.read_text(encoding='utf-8')}")
    path.chmod(0o755)
    return str(path)


def strip_dsh_outer_sandbox(monkeypatch) -> None:
    """Run the fake dsh without the live Seatbelt profile (the argv the driver built is kept)."""
    from subagent.providers.dsh import DshProcess

    real_start = DshProcess._start

    def start(self, *args, **kwargs):
        wrapped = self.argv
        assert wrapped[:2] == ["/usr/bin/sandbox-exec", "-p"], wrapped[:2]
        self.argv = wrapped[3:]
        try:
            return real_start(self, *args, **kwargs)
        finally:
            self.argv = wrapped

    monkeypatch.setattr(DshProcess, "_start", start)


def dsh_fixture(tmp_path: Path, text: str) -> Path:
    path = tmp_path / "dsh-fixture.jsonl"
    lines = [
        {"type": "session", "sessionId": "session-h11", "cwd": "/w"},
        {"type": "status", "phase": "turn_start", "turn": 1},
        {"type": "status", "phase": "step_start", "turn": 1, "step": 1},
        {"type": "text", "text": text},
        {"type": "status", "phase": "step_end", "turn": 1, "step": 1,
         "usage": {"inputTokens": 10, "outputTokens": 5, "totalTokens": 15}},
        {"type": "status", "phase": "turn_end", "turn": 1, "reason": {"kind": "completed"}},
        {"type": "final", "sessionId": "session-h11", "reason": {"kind": "completed"},
         "text": text},
    ]
    path.write_text("\n".join(json.dumps(line) for line in lines) + "\n")
    return path


def read_calls(path: Path) -> list[dict]:
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text().splitlines() if line.strip()]


def build(tmp_path: Path, providers: dict[str, Any], *, plan: str | None = None,
          trace: bool = True, **overrides):
    """(settings, registry, dispatcher) with a trace file at tmp_path/trace.jsonl."""
    overrides.setdefault("child_env_passthrough", list(DSH_PASSTHROUGH))
    overrides.setdefault("run_timeout", 30)
    if trace:
        overrides["trace"] = str(tmp_path / "trace.jsonl")
    settings = make_settings(tmp_path, providers=providers, **overrides)
    if plan is not None:
        plan_path = tmp_path / "lane-plan.md"
        plan_path.write_text(plan)
        cfg_path = tmp_path / "subagent.toml"
        cfg_path.write_text(cfg_path.read_text()
                            + f"\n[envelope]\nlane_plan = {json.dumps(str(plan_path))}\n")
        settings = config.load(extra=cfg_path)
        settings.session_root.mkdir(parents=True, exist_ok=True)
    registry = Registry(settings, start_reaper=False,
                        trace=Trace(tmp_path / "trace.jsonl") if trace else None)
    return settings, registry, RegistryDispatcher(registry, settings)


def seed_percent(settings, lane: str, percent: float) -> None:
    LaneStatusStore(settings.session_root).record_usage(lane, {
        "kind": "percent", "used_percent": percent, "resets_at": 1796743897, "observed_at": None})


def request(workspace: Path | str, provider: str = "glm", *, node: str = "n",
            prompt: str = "do the thing", verification: str = "true") -> TaskRequest:
    return TaskRequest(
        request_id=f"root/{node}", attempt=1, attempt_id=f"root/{node}#a1", root_run_id="root",
        run_path=node, node_id=node, role=None, provider=provider, model=None, prompt=prompt,
        instructions=None, workspace=str(workspace), verification=verification, max_steps=None,
        timeout_s=30.0)


def run_task(dispatcher: RegistryDispatcher, req: TaskRequest) -> TaskOutcome:
    return dispatcher.run(req, heartbeat=lambda d: None, cancelled=threading.Event())


def trace_text(tmp_path: Path) -> str:
    path = tmp_path / "trace.jsonl"
    return path.read_text() if path.exists() else ""


# ---- one rig per shipped driver -------------------------------------------------------------------

DRIVER_LANES = {"claude": "glm", "dsh": "deepseek", "antigravity": "gemini"}
SECRETS = {"AWS_SECRET_ACCESS_KEY": "h11-aws-secret-value", "GH_TOKEN": "h11-gh-token-value",
           "DB_PASSWORD": "h11-db-password-value", "OTHER_PROVIDER_KEY": "h11-other-key-value",
           "H11_PLAIN_UNLISTED": "h11-plain-unlisted-value"}


class Rig:
    """A real Registry behind RegistryDispatcher for one driver, with that driver's fake spawn.

    spawns() is the list of children that were started (claude and antigravity: the process-factory
    calls; dsh: the invocations the fake `dsh` binary recorded). Every security assertion first
    checks that list, so a check on a child's env or argv cannot pass for lack of a child."""

    def __init__(self, tmp_path: Path, monkeypatch, driver: str, *, text: str = "done",
                 plan: str | None = None, dsh_exit: int = 0):
        self.tmp_path, self.driver = tmp_path, driver
        self.lane = DRIVER_LANES[driver]
        self.key = "h11-key-" + driver + "-9f8e7d6c5b4a"
        self.workspace = tmp_path / "ws"
        self.workspace.mkdir(exist_ok=True)
        self._spawned = patch_spawns(monkeypatch, text)
        self.record = tmp_path / "dsh-calls.jsonl"
        providers: dict[str, Any] = {}
        # A second provider's key sits in the parent environment: no child may see it.
        monkeypatch.setenv("GLM_API_KEY", "h11-glm-key-1a2b3c4d5e6f")
        monkeypatch.setenv("DEEPSEEK_API_KEY", "h11-deepseek-key-1a2b3c4d5e6f")
        if driver == "claude":
            providers["glm"] = claude_provider("glm", "GLM_API_KEY")
            self.key = "h11-glm-key-1a2b3c4d5e6f"
        elif driver == "dsh":
            providers["deepseek"] = dsh_provider(fake_dsh_binary(tmp_path))
            self.key = "h11-deepseek-key-1a2b3c4d5e6f"
            strip_dsh_outer_sandbox(monkeypatch)
            monkeypatch.setenv("FAKE_DSH_RECORD", str(self.record))
            monkeypatch.setenv("FAKE_DSH_FIXTURE", str(dsh_fixture(tmp_path, text)))
            monkeypatch.setenv("FAKE_DSH_EXIT", str(dsh_exit))
            monkeypatch.delenv("FAKE_DSH_STDERR", raising=False)
            monkeypatch.delenv("FAKE_DSH_NO_READY", raising=False)
        else:
            providers["gemini"] = agy_provider()
        for name, value in SECRETS.items():
            monkeypatch.setenv(name, value)
        self.settings, self.registry, self.dispatcher = build(tmp_path, providers, plan=plan)
        self.agents: list[Any] = []
        real_create = self.registry.create_agent

        def create(*args, **kwargs):
            agent = real_create(*args, **kwargs)
            self.agents.append(agent)
            return agent

        self.registry.create_agent = create

    def spawns(self) -> list[dict[str, Any]]:
        """[{argv, env, cwd}] of each child started. For dsh `env` holds the recorded subset and
        `env_keys` every name present."""
        if self.driver == "dsh":
            return [{"argv": c["argv"], "env": c["env"], "env_keys": c["env_keys"], "cwd": c["cwd"],
                     "stdin": c["stdin"]} for c in read_calls(self.record)]
        return [{"argv": p.argv, "env": p.env, "env_keys": sorted(p.env), "cwd": p.cwd,
                 "stdin": ""} for p in self._spawned]

    def run(self, workspace: Path | str | None = None, **kw) -> TaskOutcome:
        return run_task(self.dispatcher, request(workspace or self.workspace, self.lane, **kw))

    def close(self) -> None:
        self.registry.shutdown()
