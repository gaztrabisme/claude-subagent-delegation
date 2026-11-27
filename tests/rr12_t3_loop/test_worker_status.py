"""RR-12 T3 rule 6 (S132): loop._delegation_rounds writes each worker's own status.

Shapes follow loop.run_parallel: the round result carries the merged ``status``
and ``tests`` plus ``tasks`` (one dict per worker: ``name``, own ``status``, in
worker order); ``blocks`` (``result["_runs"]``) hold one block per worker, in
the same order, each with ``run_id``/``provider``/``model``/``usage``/``credits``/``cost``.
Nothing else in the rounds[] entry changes.
"""

from __future__ import annotations

import pytest

from subagent.loop import loop

TESTS = {"passed": False, "cmd": "npm test", "counts": {"total": 2, "passed": 1, "failed": 1}}


def block(rid: str, provider: str = "glm") -> dict:
    return {"run_id": rid, "provider": provider, "model": "m",
            "usage": {"input": 1, "output": 1, "cache_read": 0, "cache_write": 0, "turns": 2},
            "credits": None, "cost": {"provider_usd": 0.0, "counterfactual_usd": 0.0}}


def parallel(round_status: str, own: list[str]) -> tuple[dict, list[dict]]:
    names = ["a", "b", "c"][: len(own)]
    result = {"status": round_status, "tasks": [{"name": n, "status": s}
                                                for n, s in zip(names, own, strict=True)],
              "tests": TESTS, "seconds": 5}
    return result, [block(f"w-{n}") for n in names]


@pytest.mark.parametrize("own_b", ["failed", "timeout", "no_report", "backend_error", "partial"])
def test_parallel_worker_entries_carry_their_own_status(own_b):
    result, blocks = parallel("partial", ["done", own_b])
    rounds = loop._delegation_rounds(result, blocks)
    assert [r["run_id"] for r in rounds] == ["w-a", "w-b"]
    assert rounds[0]["status"] == "done"
    assert rounds[1]["status"] == own_b


def test_three_workers_each_get_their_own_status():
    result, blocks = parallel("partial", ["done", "timeout", "done"])
    assert [r["status"] for r in loop._delegation_rounds(result, blocks)] == [
        "done", "timeout", "done"]


def test_round_status_is_not_copied_when_it_differs_from_the_workers():
    result, blocks = parallel("tests_failed", ["done", "done"])
    assert [r["status"] for r in loop._delegation_rounds(result, blocks)] == ["done", "done"]


def test_other_fields_stay_round_level_in_parallel():
    # guard: passes on the current code as well
    result, blocks = parallel("partial", ["done", "failed"])
    result["violations"] = [{"file": "tests/x.py", "change": "modified"}]
    result["tier"] = "easy"
    for r in loop._delegation_rounds(result, blocks):
        assert r["tests"] == TESTS and r["seconds"] == 5
        assert r["violations"] == result["violations"] and r["tier"] == "easy"
        assert r["provider"] == "glm" and r["usage"]["turns"] == 2


def test_single_worker_round_status_unchanged():
    # guard: passes on the current code as well
    result = {"status": "tests_failed", "tests": TESTS, "seconds": 3}
    rounds = loop._delegation_rounds(result, [block("r1")])
    assert len(rounds) == 1 and rounds[0]["status"] == "tests_failed"


def test_single_worker_round_with_no_tasks_key_and_multiple_blocks_keeps_round_status():
    # guard: an implementer round with fallback attempts has several blocks and no tasks
    result = {"status": "done", "tests": TESTS, "seconds": 3}
    rounds = loop._delegation_rounds(result, [block("r1"), block("r2")])
    assert [r["status"] for r in rounds] == ["done", "done"]
