"""Fakes for the G1u tests: a git project, fake runs, a fake Worker, a fake reviewer agent."""

from __future__ import annotations

import dataclasses
import json
import os
import subprocess
import threading
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from subagent.loop import loop
from tests.conftest import make_settings

from ..g1t.helpers import BAD_IDS, BAD_VALUES, INF, NAN  # noqa: F401  (re-exported)

GIT_ENV = {
    "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t", "GIT_COMMITTER_NAME": "t",
    "GIT_COMMITTER_EMAIL": "t@t", "GIT_CONFIG_GLOBAL": "/dev/null", "GIT_CONFIG_NOSYSTEM": "1",
}


def make_repo(tmp_path: Path) -> tuple[Path, list[dict]]:
    """A one-commit git project with two parallel tasks (a, b) and a plan file for a single round."""
    root = tmp_path / "repo"
    (root / ".subagent" / "plans").mkdir(parents=True)
    (root / "src").mkdir()
    (root / "src" / "a.txt").write_text("init\n", encoding="utf-8")
    (root / "src" / "b.txt").write_text("init\n", encoding="utf-8")
    (root / ".gitignore").write_text(".subagent/\n", encoding="utf-8")
    env = {**os.environ, **GIT_ENV}
    subprocess.run(["git", "init", "-q", "-b", "main"], cwd=root, env=env, check=True)
    subprocess.run(["git", "add", "-A"], cwd=root, env=env, check=True)
    subprocess.run(["git", "-c", "commit.gpgsign=false", "commit", "-qm", "init"],
                   cwd=root, env=env, check=True)
    plans = root / ".subagent" / "plans"
    (plans / "a.md").write_text("build a", encoding="utf-8")
    (plans / "b.md").write_text("build b", encoding="utf-8")
    (plans / "single.md").write_text("build it", encoding="utf-8")
    tasks = [
        {"name": "a", "plan": str(plans / "a.md"), "files": ["src/a.txt"]},
        {"name": "b", "plan": str(plans / "b.md"), "files": ["src/b.txt"]},
    ]
    return root, tasks


def fake_run(credits: Any, run_id: str = "run-x") -> SimpleNamespace:
    return SimpleNamespace(
        usage=SimpleNamespace(credits=credits, as_dict=lambda: {"input": 1}),
        run_id=run_id, lane="p", provider="p", cost=None, state="completed",
        finish_reason="stop", deadline=None, worked=True, guard_verdicts=[],
        pre_verify_result={"violations": [], "changed_files": []},
        verification_result=None,
    )


def worker_class(credits_by_plan: dict[str, Any]):
    """A Worker whose run reports credits chosen by a word in the prompt ('build a' ...)."""

    class FakeWorker:
        def __init__(self, server, proj, test_cmd, guard=None, live=None, override_envelope=None):
            self.proj = proj
            self.agent = None
            self.run = None
            self.model = "fake"
            self.fallback_note = None

        def run_round(self, candidates, fallback, prompt, source_chars=None):
            credits = next((v for k, v in credits_by_plan.items() if k in prompt), None)
            self.run = fake_run(credits, run_id=f"run-{abs(hash(prompt)) % 9999}")
            (self.proj / ".subagent").mkdir(parents=True, exist_ok=True)
            (self.proj / ".subagent" / "result.json").write_text(
                json.dumps({"status": "done", "summary": "ok"}), encoding="utf-8")
            return self

        def _guard_denials(self):
            return []

    return FakeWorker


def round_args(**kw):
    base = {"tier": "normal", "provider": None, "model": None, "continue_session": False,
            "feedback": None, "feedback_file": None, "test_output": "", "plan": None,
            "parallel": None, "test_outline": None}
    base.update(kw)
    return SimpleNamespace(**base)


def parallel_work(tmp_path, monkeypatch, credits: dict[str, Any]) -> dict:
    """Run the real `loop._parallel_work` over two fake workers; keys of `credits` are 'a'/'b'."""
    from subagent.loop import checkpoint
    from subagent.loop.common import state_dir
    from subagent.loop.events import LogSink

    root, tasks = make_repo(tmp_path)
    settings = make_settings(root)
    # S0 3b: no whole-suite default; these tests cover loop mechanics with an explicit check.
    settings = dataclasses.replace(settings, loop=dataclasses.replace(settings.loop, test_cmd="true"))
    state_dir(root)
    cp = checkpoint.create(root, "before parallel")
    log = root / ".subagent" / "logs" / "parallel.log"
    log.parent.mkdir(parents=True, exist_ok=True)
    sink = LogSink(log)
    server = SimpleNamespace(settings=settings, registry=SimpleNamespace(agents=lambda: []))
    info = {"test_globs": [], "test_cmd": "", "language": "python", "files": []}
    monkeypatch.setattr(loop, "Worker",
                        worker_class({"build a": credits.get("a"), "build b": credits.get("b")}))
    return loop._parallel_work(root, server, round_args(), tasks, info, "", {"parallel": {}}, cp,
                               log, sink, None)


def single_round(tmp_path, monkeypatch, credits: Any) -> dict:
    """Run the real `loop.run_round` over one fake worker."""
    root, _ = make_repo(tmp_path)
    settings = make_settings(root)
    # S0 3b: no whole-suite default; these tests cover loop mechanics with an explicit check.
    settings = dataclasses.replace(settings, loop=dataclasses.replace(settings.loop, test_cmd="true"))
    server = SimpleNamespace(settings=settings, registry=SimpleNamespace(agents=lambda: []))
    monkeypatch.setattr(loop, "Worker", worker_class({"build it": credits}))
    args = round_args(plan=str(root / ".subagent" / "plans" / "single.md"))
    return loop.run_round(root, server, args, live_view=False)


class FakeAgents:
    """create_agent/adopt/delegate fakes: attempt i reports credits `per_attempt[i]`."""

    def __init__(self, root: Path, per_attempt: list, write: tuple[str, dict] | None = None):
        self.root, self.per_attempt, self.write, self.n = root, per_attempt, write, 0
        outer = self

        class Run:
            def __init__(self, credits):
                self.done = threading.Event()
                self.done.set()
                self.usage = SimpleNamespace(credits=credits, as_dict=lambda: {"input": 1})
                self.state, self.finish_reason = "completed", "stop"
                self.run_id, self.lane, self.provider, self.cost = "run-x", "p", "p", None

        class Agent:
            cfg = SimpleNamespace(run_timeout=5)
            agent_id = "agent-x"

            def __init__(self):
                self.guard_context = {}

            def delegate(self, text, verification, on_event=None, distill=False, **kw):
                i = outer.n
                outer.n += 1
                if outer.write is not None and i == len(outer.per_attempt) - 1:
                    rel, data = outer.write
                    path = outer.root / rel
                    path.parent.mkdir(parents=True, exist_ok=True)
                    path.write_text(json.dumps(data))
                return Run(outer.per_attempt[min(i, len(outer.per_attempt) - 1)])

            follow_up = delegate

            def close(self, *a, **k):
                pass

        self.agent_cls = Agent
        self.server = SimpleNamespace(
            registry=SimpleNamespace(create_agent=lambda *a, **k: Agent(),
                                     adopt=lambda *a, **k: Agent()),
            settings=SimpleNamespace(guard_secret_env_names=[]),
        )


def review_result(root: Path, credits_per_attempt: list) -> dict:
    """Run the real `loop._run_reviewer`; the reviewer writes its verdict on the last attempt."""
    fake = FakeAgents(root, credits_per_attempt, ("." + "subagent/review/result.json",
                                                  {"verdict": "ok"}))
    return loop._run_reviewer(root, fake.server, ("p", "m"), "review it", "result.json",
                              "code review", "detail")
