"""G1l round 2, item 2: the delegation record the loop really writes carries an int
``round_index`` on every rounds[] entry, and passes the trace schema check.

Driven offline through the fake CLIs, as tests/loop does: ``run`` single, ``run --parallel``
and ``run --auto``. These are compensating checks; they pass on the current build (guards).
"""

from __future__ import annotations

import json
import unittest

from ..loop import test_loop_parallel as _par
from ..loop.helpers import Sandbox, for_drivers, need
from ..test_trace_schema import problems


def delegations(sandbox: Sandbox) -> list[dict]:
    trace = sandbox.tmp / "sessions" / "trace.jsonl"
    assert trace.exists(), "no trace written under the sandbox session root"
    recs = [json.loads(line) for line in trace.read_text().splitlines() if line.strip()]
    return [r for r in recs if r.get("kind") == "delegation"]


def check(case: unittest.TestCase, record: dict, min_rounds: int = 1) -> list:
    case.assertEqual(problems(record), [])
    rounds = record["rounds"]
    case.assertGreaterEqual(len(rounds), min_rounds)
    for e in rounds:
        case.assertIs(type(e.get("round_index")), int, e)
        case.assertGreaterEqual(e["round_index"], 1)
    return rounds


@need("git", "node", "npm")
class RoundIndexSingle(Sandbox):
    def test_single_run_record(self):
        root = self.node_project()
        self.write_config(review_tests=False)
        code, r = self.delegate("run", "--plan", ".subagent/PLAN.md", cwd=root, scenario="good")
        self.assertEqual(r["status"], "done", r)
        recs = delegations(self)
        self.assertEqual(len(recs), 1)
        self.assertEqual(recs[0]["mode"], "single")
        rounds = check(self, recs[0])
        self.assertEqual({e["round_index"] for e in rounds}, {1})


@need("git", "node", "npm")
class RoundIndexParallel(_par.Parallel):
    def test_parallel_run_record(self):
        root = self.project({"ab.test.js": _par.AB_TEST})
        code, r = self.delegate("run", "--parallel", ".subagent/parallel.json", cwd=root,
                                scenario="par")
        self.assertEqual(r["status"], "done", r)
        recs = delegations(self)
        self.assertEqual(len(recs), 1)
        self.assertEqual(recs[0]["mode"], "parallel")
        rounds = check(self, recs[0], min_rounds=2)
        self.assertEqual({e["round_index"] for e in rounds}, {1})
        self.assertTrue(all(e.get("status_source") == "worker" for e in rounds))


@need("git", "node", "npm")
class RoundIndexAutopilot(Sandbox):
    def test_autopilot_record_numbers_rounds(self):
        root = self.node_project()
        self.write_config(review_tests=False)
        code, r = self.delegate("run", "--plan", ".subagent/PLAN.md", "--auto", cwd=root,
                                scenario="auto", env={"AUTO_SCENARIO": "fixloop"})
        self.assertEqual(r["status"], "done", r)
        recs = delegations(self)
        self.assertEqual(len(recs), 1)
        self.assertEqual(recs[0]["mode"], "auto")
        rounds = check(self, recs[0], min_rounds=2)
        indexes = [e["round_index"] for e in rounds]
        self.assertEqual(indexes, sorted(indexes))
        self.assertGreater(len(set(indexes)), 1)  # fixloop runs several worker rounds


for_drivers(RoundIndexSingle)
for_drivers(RoundIndexParallel)
for_drivers(RoundIndexAutopilot)
