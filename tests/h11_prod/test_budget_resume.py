"""Budget, admission and resume on the production path, with the real Admission, Ledger, Journal and
RegistryDispatcher (SQLite, no Temporal server). The activities are called the way the Temporal worker
calls them: `admit`, then `run_task`. Needs the graph extra (`uv sync --extra graph`) for the module
import; a missing extra fails collection, it does not skip."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

import pytest

from subagent.graph.activities import GraphContext, bind
from subagent.graph.admission import Admission, Workers
from subagent.graph.dispatch import TaskRequest
from subagent.graph.exceptions import ExceptionQueue
from subagent.graph.journal import Journal
from subagent.graph.ledger import Ledger
from subagent.graph.server import GraphSettings
from subagent.graph.store import Store

from ._helpers import build, claude_provider, patch_spawns, request

ROOT = "root"
NODE = "n"


class Counting:
    """Wraps a dispatcher: how many times the production dispatcher was asked to run a task."""

    def __init__(self, inner):
        self.inner, self.calls = inner, 0

    def run(self, req, *, heartbeat, cancelled):
        self.calls += 1
        return self.inner.run(req, heartbeat=heartbeat, cancelled=cancelled)


class Plant:
    """One 'worker process': a Store on a shared SQLite file, a Registry, spawn recording."""

    def __init__(self, tmp_path: Path, monkeypatch, *, cap: float = 1.0, state: str = "graph-state"):
        self.tmp_path = tmp_path
        self.ws = tmp_path / "ws"
        self.ws.mkdir(exist_ok=True)
        monkeypatch.setenv("GLM_API_KEY", "h11-budget-key-1a2b3c4d")
        self.spawned = patch_spawns(monkeypatch)
        self.settings, self.registry, dispatcher = build(
            tmp_path, {"glm": claude_provider("glm")}, trace=False)
        self.dispatcher = Counting(dispatcher)
        self.state_dir = tmp_path / state
        self.state_dir.mkdir(exist_ok=True)
        self.store = Store(self.state_dir / "graph.sqlite3")
        self.ledger = Ledger(self.store)
        self.ledger.ensure_pool("default", cap)
        self.journal = Journal(self.store)
        self.workers = Workers(self.store)
        self.worker_id = self.workers.register(12345)
        self.admission = Admission(self.store, self.ledger, self.journal, caps={"glm": 2},
                                   workers=self.workers)
        self.ctx = GraphContext(self.store, self.ledger, self.journal, self.admission,
                                ExceptionQueue(self.store), self.dispatcher, self.settings,
                                GraphSettings(state_dir=self.state_dir), self.worker_id)
        self.fns = {getattr(fn, "__temporal_activity_definition").name.rsplit(".", 1)[-1]: fn
                    for fn in bind(self.ctx)}

    def call(self, name: str, *args):
        return asyncio.run(self.fns[name](*args))

    def open_root(self, requested: float | None = None):
        return self.ledger.open_root(root_run_id=ROOT, pool="default", requested_usd=requested,
                                     graph_id="g", graph_hash="h")

    def admit(self, reserve: float, attempt: int = 1) -> dict:
        return self.call("admit", {"request_id": f"{ROOT}/{NODE}", "attempt": attempt,
                                   "root_run_id": ROOT, "run_path": ROOT, "node_id": NODE,
                                   "lane": "glm", "priority": 3, "reserve_usd": reserve})

    def task(self, attempt: int = 1) -> TaskRequest:
        req = request(self.ws, "glm", node=NODE)
        return TaskRequest.from_dict({**req.as_dict(), "attempt": attempt,
                                      "attempt_id": f"{ROOT}/{NODE}#a{attempt}",
                                      "request_id": f"{ROOT}/{NODE}", "run_path": ROOT})

    def run_task(self, lease_id: str, attempt: int = 1) -> dict:
        return self.call("run_task", {"lease_id": lease_id, "task": self.task(attempt).as_dict()})

    def entry(self, attempt: int = 1):
        return self.journal.get(f"{ROOT}/{NODE}", attempt)

    def close(self):
        self.registry.shutdown()


@pytest.fixture
def plant(tmp_path, monkeypatch):
    made: list[Plant] = []

    def make(**kw) -> Plant:
        made.append(Plant(tmp_path, monkeypatch, **kw))
        return made[-1]

    yield make
    for p in made:
        p.close()


def test_a_request_whose_estimate_exceeds_the_cap_is_refused_and_never_dispatched(plant):
    p = plant(cap=1.0)
    p.open_root(requested=0.5)
    result = p.admit(reserve=0.75)  # the estimate is above the root's 0.5 cap
    assert result["status"] == "refused" and result["reason"] == "budget_exhausted", result
    assert result["lease"] is None
    assert p.dispatcher.calls == 0 and p.spawned == [], "a refused task reached the dispatcher"
    assert p.ledger.account(ROOT).spent_usd == 0.0 and p.ledger.account(ROOT).reserved_usd == 0.0
    assert p.entry().phase == "released"
    # Even a worker that is handed the task anyway cannot run it: the attempt is released.
    outcome = p.run_task("ls-none")
    assert outcome["status"] == "interrupted" and "released" in (outcome["error"] or ""), outcome
    assert p.dispatcher.calls == 0 and p.spawned == [], "run_task dispatched a refused task"


def test_a_request_inside_the_cap_dispatches_once_and_settles(plant):
    p = plant(cap=1.0)
    p.open_root(requested=0.5)
    admitted = p.admit(reserve=0.25)
    assert admitted["status"] == "granted", admitted
    assert p.ledger.account(ROOT).reserved_usd == 0.25
    outcome = p.run_task(admitted["lease"]["lease_id"])
    assert len(p.spawned) == 1, "the dispatcher never ran a child: the budget checks would be vacuous"
    assert outcome["status"] == "completed" and outcome["replayed"] is False
    entry = p.entry()
    assert entry.phase == "settled" and entry.charged_usd == 0.25
    account = p.ledger.account(ROOT)
    assert (account.spent_usd, account.reserved_usd) == (0.25, 0.0)
    assert account.remaining_usd == 0.25


def test_resume_after_a_restart_does_not_redispatch_a_settled_task(plant, tmp_path, monkeypatch):
    first = plant(cap=1.0)
    first.open_root(requested=0.5)
    lease = first.admit(reserve=0.25)["lease"]["lease_id"]
    first.run_task(lease)
    assert len(first.spawned) == 1
    spent = first.ledger.account(ROOT).spent_usd
    # A new worker process: new Store connection on the same file, new Registry, empty spawn list.
    second = plant(cap=1.0)
    assert second.spawned is not first.spawned
    again = second.run_task(lease)
    assert again["replayed"] is True and again["status"] == "completed"
    assert second.dispatcher.calls == 0 and second.spawned == [], "a settled task was redispatched"
    assert second.ledger.account(ROOT).spent_usd == spent, "a replay charged the budget twice"
    readmit = second.admit(reserve=0.25)  # a retried admit is idempotent too
    assert readmit["status"] in ("granted", "refused") and second.spawned == []


def test_a_finished_but_unsettled_task_is_settled_on_resume_without_a_new_child(plant):
    p = plant(cap=1.0)
    p.open_root(requested=0.5)
    lease = p.admit(reserve=0.25)["lease"]["lease_id"]
    from subagent.graph.dispatch import TaskOutcome

    done = TaskOutcome(status="completed", result_text="from the first worker", cost_usd=0.125)
    with p.store.txn() as conn:
        p.journal.advance(conn, f"{ROOT}/{NODE}", 1, "dispatched", worker_id=p.worker_id)
        p.journal.advance(conn, f"{ROOT}/{NODE}", 1, "finished", outcome=done.as_dict())
    outcome = p.run_task(lease)
    assert outcome["replayed"] is True and outcome["result_text"] == "from the first worker"
    assert p.dispatcher.calls == 0 and p.spawned == []
    assert p.entry().phase == "settled"
    assert p.ledger.account(ROOT).spent_usd == 0.125  # the actual, not the reservation


def test_a_dispatched_task_whose_worker_died_is_interrupted_not_rerun(plant):
    p = plant(cap=1.0)
    p.open_root(requested=0.5)
    lease = p.admit(reserve=0.25)["lease"]["lease_id"]
    with p.store.txn() as conn:  # the first worker took it and died: it never registered as alive
        p.journal.advance(conn, f"{ROOT}/{NODE}", 1, "dispatched", worker_id="w-dead")
    outcome = p.run_task(lease)
    assert outcome["status"] == "interrupted" and "worker_dead" in (outcome["error"] or "")
    assert p.dispatcher.calls == 0 and p.spawned == [], "an in-flight task was dispatched a second time"
    assert p.entry().phase == "interrupted"
    assert p.ledger.account(ROOT).spent_usd == 0.25  # the reservation is charged, not lost


def test_the_journal_survives_in_sqlite_across_a_new_store(plant):
    p = plant(cap=1.0)
    p.open_root(requested=0.5)
    p.admit(reserve=0.25)
    reopened = Store(p.state_dir / "graph.sqlite3")
    entry = Journal(reopened).get(f"{ROOT}/{NODE}", 1)
    assert entry is not None and entry.phase == "admitted" and entry.reserved_usd == 0.25
    assert json.dumps(Ledger(reopened).account(ROOT).reserved_usd) == "0.25"
