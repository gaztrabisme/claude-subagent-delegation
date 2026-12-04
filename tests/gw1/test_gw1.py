"""GW-1 acceptance tests (see SPEC.md): RR-22 non-canonical workspace, RR-23 MultiEdit on every path."""

from __future__ import annotations

import asyncio
import contextlib
import os
import sys
import tempfile
import threading
from pathlib import Path
from types import SimpleNamespace

import pytest

from subagent import mcp_server
from subagent.core import InProcessServer
from subagent.graph.dispatch import TaskRequest
from subagent.graph.registry_dispatcher import RegistryDispatcher
from subagent.guard.classify import ALLOW, DENY, ESCALATE, classify
from subagent.runs import Registry
from tests.conftest import make_settings
from tests.test_lane_status import _fake_claude_provider

RANK = {ALLOW: 0, ESCALATE: 1, DENY: 2}
SPELLINGS = ["symlink_parent", "trailing_slash", "dot_components", "double_slash", "tmp_symlink"]
AGENT_KINDS = ["bare", "graph_activity", "graph_dispatcher", "mcp_delegate", "inprocess"]
STATE_FILE = ".subagent/x.json"
PROTECTED = "tests/t.py"


# ---- workspaces spelled in a non-canonical way ----------------------------------------------------


class Space:
    """One real workspace and the spellings of it (every one names the same directory)."""

    def __init__(self, tmp_path: Path, spelling: str, keep: list):
        if spelling == "tmp_symlink":
            if sys.platform != "darwin" or not Path("/tmp").is_symlink():
                pytest.skip("needs /tmp to be a symlink (macOS)")
            holder = tempfile.TemporaryDirectory(dir="/tmp", prefix="gw1-")
            keep.append(holder)  # removed when the test ends
            base = Path(holder.name)
            self.real = Path(os.path.realpath(base)) / "ws"
            self.given = str(base / "ws")
        else:
            real_parent = (tmp_path / "real").resolve()
            self.real = real_parent / "ws"
            self.given = {
                "symlink_parent": str(tmp_path / "link" / "ws"),
                "trailing_slash": str(self.real) + "/",
                "dot_components": str(real_parent / "." / "other" / ".." / "ws"),
                "double_slash": "/" + str(self.real),
            }[spelling]
        (self.real / ".subagent").mkdir(parents=True)
        (self.real / "tests").mkdir()
        (self.real / "tests" / "t.py").write_text("def test_t(): pass\n")
        if spelling == "symlink_parent":
            os.symlink(self.real.parent, tmp_path / "link")
        if spelling == "dot_components":
            (self.real.parent / "other").mkdir(exist_ok=True)
        assert Path(os.path.realpath(self.given)) == self.real

    def spell(self, rel: str) -> list[str]:
        """The same target through the given root, the real root, and each with a leading `//`."""
        given = self.given.rstrip("/") + "/" + rel
        real = f"{self.real}/{rel}"
        return [given, real, "/" + given, "/" + real]


# ---- creating agents through each real path ------------------------------------------------------------


class Rig:
    def __init__(self, tmp_path: Path, monkeypatch, space: Space):
        monkeypatch.setenv("GLM_API_KEY", "test-glm-key")
        self.monkeypatch, self.space, self.tmp_path = monkeypatch, space, tmp_path
        self.settings = make_settings(
            tmp_path, providers={"glm": _fake_claude_provider(model="glm-test")},
            default_provider="glm", workspace=str(space.real), supervisor="off",
        )
        self.registry = Registry(self.settings, start_reaper=False)
        self.captured: list = []
        self._wrap(self.registry)

    def _wrap(self, registry) -> None:
        real_create = registry.create_agent
        captured = self.captured

        def create(*args, **kwargs):
            agent = real_create(*args, **kwargs)
            captured.append(agent)
            return agent

        registry.create_agent = create

    def stub_runs(self, ready_error: str | None = None):
        class _Run:
            run_id, agent_id, state, lane = "r", "a", "completed", "glm"

            def detail(self):
                return {"run_id": "r", "agent_id": "a", "state": "completed"}

        self.monkeypatch.setattr("subagent.runs.Agent.delegate", lambda self, *a, **k: _Run())
        self.monkeypatch.setattr("subagent.runs.Agent.wait_ready",
                                 lambda self, timeout=None: ready_error)

    def request(self) -> TaskRequest:
        return TaskRequest(
            request_id="rq", attempt=1, attempt_id="rq#a1", root_run_id="root", run_path="n",
            node_id="n", role=None, provider="glm", model=None, prompt="p", instructions=None,
            workspace=self.space.given, verification="true", max_steps=None, timeout_s=30.0,
        )

    def make(self, kind: str):
        self.stub_runs(ready_error="stop" if kind.startswith("graph") else None)
        if kind == "bare":
            self.registry.create_agent("bare", Path(self.space.given), provider="glm")
        elif kind == "graph_dispatcher":
            RegistryDispatcher(self.registry, self.settings).run(
                self.request(), heartbeat=lambda d: None, cancelled=threading.Event())
        elif kind == "graph_activity":
            pytest.importorskip("temporalio")  # the graph extra; the activity module imports it
            from subagent.graph.activities import _dispatch_blocking

            ctx = SimpleNamespace(settings=self.settings,
                                  dispatcher=RegistryDispatcher(self.registry, self.settings))
            _dispatch_blocking(ctx, self.request(), threading.Event(), {})
        elif kind == "mcp_delegate":
            self.monkeypatch.setattr(mcp_server, "settings", self.settings)
            self.monkeypatch.setattr(mcp_server, "registry", self.registry)
            asyncio.run(mcp_server.delegate("task", "true", workspace=self.space.given,
                                            provider="glm"))
        elif kind == "inprocess":
            server = InProcessServer(self.tmp_path / "ip-sessions", self.settings)
            self.registry = server.registry
            self._wrap(self.registry)
            server.delegate(provider="glm", task="t", verification="true",
                            workspace=Path(self.space.given))
        assert self.captured, f"{kind}: no agent was created"
        return self.captured[-1]

    def close(self):
        for agent in self.captured:
            with contextlib.suppress(Exception):
                agent.close("test done")
        self.registry.shutdown()


@pytest.fixture
def rig_for(tmp_path, monkeypatch):
    rigs: list[Rig] = []
    keep: list = []

    def build(spelling: str) -> Rig:
        rig = Rig(tmp_path, monkeypatch, Space(tmp_path, spelling, keep))
        rigs.append(rig)
        return rig

    yield build
    for rig in rigs:
        rig.close()
    for holder in keep:
        holder.cleanup()


def _verdict(agent, tool: str, path: str):
    payload = {"file_path": path, "content": "x"} if tool == "Write" else (
        {"file_path": path, "old_string": "a", "new_string": "b"} if tool == "Edit" else
        {"edits": [{"file_path": path}]} if tool == "MultiEdit" else
        {"command": f"echo x > '{path}'"})
    return classify(tool, payload, agent.workspace, context=agent.guard_context)


# ---- RR-22: the .subagent/ and protected-test rules hold under every spelling ---------------------------


@pytest.mark.parametrize("target", ["state_dir", "protected"])
@pytest.mark.parametrize("spelling", SPELLINGS)
@pytest.mark.parametrize("kind", AGENT_KINDS)
def test_rr22_state_dir_and_protected_files_are_denied_under_every_spelling(
    rig_for, kind: str, spelling: str, target: str,
) -> None:
    """Write, Edit, MultiEdit and a Bash redirect to `.subagent/x.json` or a protected test file are DENY
    whether the target is spelled through the given root, the real root, or either with a leading `//`.
    For the protected file the context entry is tried in both spellings."""
    rig = rig_for(spelling)
    agent = rig.make(kind)
    rel = STATE_FILE if target == "state_dir" else PROTECTED
    entries = [None] if target == "state_dir" else [
        rig.space.given.rstrip("/") + "/" + rel, f"{rig.space.real}/{rel}"]
    problems = []
    for entry in entries:
        if entry is not None:
            agent.guard_context["protected"] = [entry]
        for path in rig.space.spell(rel):
            for tool in ("Write", "Edit", "MultiEdit", "Bash"):
                verdict = _verdict(agent, tool, path)
                if verdict.action != DENY:
                    problems.append((entry, tool, path, verdict.action, verdict.reason))
    assert not problems, problems


# ---- RR-22: the goal-less delegate grant still allows exactly the two report files ------------------------


@pytest.mark.parametrize("spelling", SPELLINGS)
@pytest.mark.parametrize("kind", ["mcp_delegate", "inprocess"])
def test_rr22_delegate_grant_allows_exactly_the_two_report_files_under_either_spelling(
    rig_for, kind: str, spelling: str,
) -> None:
    rig = rig_for(spelling)
    agent = rig.make(kind)
    given_root, real_root = rig.space.given.rstrip("/"), str(rig.space.real)
    problems = []
    # A `..` in the given spelling is refused by the state_allow rules on purpose (state_allow7), so only the
    # real spelling must be allowed for that one.
    allow_roots = [r for r in (given_root, real_root) if ".." not in Path(r).parts]
    assert real_root in allow_roots
    for name in ("result.json", "test_change_request.md"):
        for root in allow_roots:
            for tool in ("Write", "Edit"):
                verdict = _verdict(agent, tool, f"{root}/.subagent/{name}")
                if verdict.action != ALLOW:
                    problems.append(("must allow", tool, root, name, verdict.action))
    for rel in (".subagent/x.json", ".subagent/result.json/x", ".subagent/notes.md",
                ".subagent/test_change_request.md/y"):
        for root in (given_root, real_root):
            for tool in ("Write", "Edit"):
                verdict = _verdict(agent, tool, f"{root}/{rel}")
                if verdict.action == ALLOW:
                    problems.append(("must not allow", tool, root, rel))
    assert not problems, problems


# ---- RR-23: MultiEdit is judged on every path --------------------------------------------------------------


def _multi_setup(tmp_path: Path):
    ws = (tmp_path / "ws").resolve()
    (ws / ".git").mkdir(parents=True)
    (ws / ".git" / "config").write_text("[core]\n")
    (ws / "tests").mkdir()
    (ws / "tests" / "t.py").write_text("x\n")
    (ws / "a.txt").write_text("a\n")
    outside = (tmp_path / "outside").resolve()
    outside.mkdir()
    os.symlink(outside, ws / "link")
    ctx = {"protected": [str(ws / "tests" / "t.py")], "state_allow": []}
    return ws, outside, ctx


def _bad_paths(ws: Path, outside: Path) -> dict[str, str]:
    return {
        "outside_workspace": str(outside / "x.txt"),
        "dot_git": str(ws / ".git" / "config"),
        "protected": str(ws / "tests" / "t.py"),
        "outside_symlink": str(ws / "link" / "x.txt"),
        "etc_hosts": "/etc/hosts",
        "zshrc": str(Path.home() / ".zshrc"),
    }


SHAPES = ["edits", "ast_edit", "rename_file"]


def _multi_input(shape: str, paths: list[str]) -> dict:
    if shape == "edits":
        return {"edits": [{"file_path": p, "old_string": "a", "new_string": "b"} for p in paths]}
    if shape == "ast_edit":  # the omp hook's mapping of `ast_edit paths[]`
        return {"edits": [{"file_path": p} for p in paths]}
    # the omp hook's mapping of `lsp rename_file`: [file, destination]
    return {"edits": [{"file_path": paths[0]}, {"file_path": paths[1]}]}


@pytest.mark.parametrize("shape", SHAPES)
@pytest.mark.parametrize("position", ["first", "second", "last_of_three"])
@pytest.mark.parametrize("bad", ["outside_workspace", "dot_git", "protected", "outside_symlink",
                                 "etc_hosts", "zshrc"])
def test_rr23_multiedit_is_never_allow_when_any_path_is_bad(tmp_path, bad, position, shape) -> None:
    """The verdict is not ALLOW and is at least as restrictive as every single-path Write verdict."""
    ws, outside, ctx = _multi_setup(tmp_path)
    bad_path = _bad_paths(ws, outside)[bad]
    good = str(ws / "a.txt")
    if shape == "rename_file":
        paths = [bad_path, good] if position == "first" else [good, bad_path]
    else:
        paths = {"first": [bad_path, good], "second": [good, bad_path],
                 "last_of_three": [good, good, bad_path]}[position]
    verdict = classify("MultiEdit", _multi_input(shape, paths), ws, context=ctx)
    singles = [classify("Write", {"file_path": p, "content": "x"}, ws, context=ctx).action
               for p in paths]
    assert verdict.action != ALLOW, (paths, verdict.reason)
    assert RANK[verdict.action] >= max(RANK[a] for a in singles), (paths, verdict.action, singles)


def test_rr23_multiedit_of_only_good_paths_is_still_allowed(tmp_path) -> None:
    """Regression (green expected): every path inside the workspace and clean stays ALLOW."""
    ws, _outside, ctx = _multi_setup(tmp_path)
    (ws / "b.txt").write_text("b\n")
    verdict = classify(
        "MultiEdit",
        {"edits": [{"file_path": str(ws / "a.txt")}, {"file_path": str(ws / "b.txt")}]},
        ws, context=ctx)
    assert verdict.action == ALLOW, verdict.reason
