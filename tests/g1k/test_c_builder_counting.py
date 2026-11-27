"""G1k section C (items 4 to 8): T3 builder counting follow-ups (S134).

Reuses the RR-12 T3 fixtures. A parallel delegation is written with ``mode: "parallel"``
(the delegation record's own field); one test also uses a shared round index (see
``test_shared_round_index_makes_a_delegation_parallel``). Run records carry
``tool_calls`` at top level and ``usage.output`` / ``usage.turns`` as in the trace.

Tests marked "guard" pass on the current code as well and pin behaviour that must stay.
"""

from __future__ import annotations

from typing import Any

import pytest

from ..rr12_t3.test_counting_rules import (  # noqa: F401
    FAIL,
    PASS,
    builder,
    deleg,
    entry,
    run_rec,
    settings_env,
)

VIOL = [{"file": "tests/x.py", "change": "modified"}]


def worker(rid: str, status: Any = "done", tests: Any = PASS, violations: Any = None,
           source: Any = "worker", provider: str = "glm") -> dict:
    e = entry(rid, tests, status, violations)
    e["provider"] = provider
    if source is not None:
        e["status_source"] = source
    return e


def parallel(did: str, rounds: list[dict]) -> dict:
    d = deleg(did, rounds)
    d["mode"] = "parallel"
    return d


def no_status(e: dict) -> dict:
    e.pop("status")
    return e


# ---- item 4: allow-list ----------------------------------------------------------------

@pytest.mark.parametrize("status", ["weird", "tests_failed", "stopped", "", "DONE", 5, True,
                                    ["done"], {"s": "done"}])
def test_non_parallel_entry_with_unknown_or_non_string_status_does_not_pass(
        tmp_path, capsys, status):
    recs = [run_rec("b1", True), deleg("d1", [entry("b1", PASS, status)])]
    b = builder(tmp_path, recs, capsys)
    assert b["runs"] == 1 and b["verified_passed"] == 0


def test_non_parallel_entry_with_null_status_counts_as_no_status(tmp_path, capsys):
    # guard: a null status is "no status"; passes on the current code as well
    recs = [run_rec("b1", True), deleg("d1", [entry("b1", PASS, None)])]
    assert builder(tmp_path, recs, capsys)["verified_passed"] == 1


def test_non_parallel_entry_with_done_passes(tmp_path, capsys):
    # guard
    recs = [run_rec("b1", False), deleg("d1", [entry("b1", PASS, "done")])]
    assert builder(tmp_path, recs, capsys)["verified_passed"] == 1


def test_non_parallel_entry_without_status_key_can_pass(tmp_path, capsys):
    # guard
    recs = [run_rec("b1", False), deleg("d1", [no_status(entry("b1", PASS))])]
    assert builder(tmp_path, recs, capsys)["verified_passed"] == 1


@pytest.mark.parametrize("status", ["needs_test_change", "partial", "timeout", "no_report",
                                    "failed", "backend_error", "violated_tests"])
def test_non_parallel_known_bad_statuses_still_do_not_pass(tmp_path, capsys, status):
    # guard
    recs = [run_rec("b1", True), deleg("d1", [entry("b1", PASS, status)])]
    assert builder(tmp_path, recs, capsys)["verified_passed"] == 0


@pytest.mark.parametrize("status", ["weird", "tests_failed", 5, ["done"]])
def test_parallel_worker_with_unknown_or_non_string_status_does_not_pass(
        tmp_path, capsys, status):
    recs = [run_rec("w1", True), run_rec("w2", True),
            parallel("d1", [worker("w1"), worker("w2", status)])]
    b = builder(tmp_path, recs, capsys)
    assert b["runs"] == 2 and b["verified_passed"] == 1


def test_parallel_worker_entry_without_status_never_passes(tmp_path, capsys):
    recs = [run_rec("w1", True), run_rec("w2", True),
            parallel("d1", [worker("w1"), no_status(worker("w2"))])]
    b = builder(tmp_path, recs, capsys)
    assert b["runs"] == 2 and b["verified_passed"] == 1


def test_parallel_worker_entry_with_null_status_never_passes(tmp_path, capsys):
    recs = [run_rec("w1", True), run_rec("w2", True),
            parallel("d1", [worker("w1"), worker("w2", None)])]
    assert builder(tmp_path, recs, capsys)["verified_passed"] == 1


def test_parallel_done_workers_with_status_source_pass(tmp_path, capsys):
    # guard
    recs = [run_rec("w1", False), run_rec("w2", False, "omlx"),
            parallel("d1", [worker("w1"), worker("w2", provider="omlx")])]
    b = builder(tmp_path, recs, capsys)
    assert b["runs"] == 2 and b["verified_passed"] == 2


# ---- item 5: round-wide violations -----------------------------------------------------

def test_violation_on_one_worker_blocks_every_worker_in_the_round(tmp_path, capsys):
    recs = [run_rec("w1", True), run_rec("w2", True),
            parallel("d1", [worker("w1"), worker("w2", violations=VIOL)])]
    b = builder(tmp_path, recs, capsys)
    assert b["runs"] == 2 and b["verified_passed"] == 0
    assert b["by_provider"]["glm"]["verified_passed"] == 0


def test_violation_on_first_worker_blocks_the_clean_second_one(tmp_path, capsys):
    recs = [run_rec("w1", True), run_rec("w2", True),
            parallel("d1", [worker("w1", violations=VIOL), worker("w2")])]
    assert builder(tmp_path, recs, capsys)["verified_passed"] == 0


def test_violated_tests_status_on_one_worker_blocks_the_round(tmp_path, capsys):
    recs = [run_rec("w1", True), run_rec("w2", True), run_rec("w3", True),
            parallel("d1", [worker("w1"), worker("w2", "violated_tests"), worker("w3")])]
    assert builder(tmp_path, recs, capsys)["verified_passed"] == 0


def test_clean_parallel_round_is_not_blocked(tmp_path, capsys):
    # guard: empty and null violations do not block
    recs = [run_rec("w1", False), run_rec("w2", False),
            parallel("d1", [worker("w1", violations=[]), worker("w2", violations=None)])]
    assert builder(tmp_path, recs, capsys)["verified_passed"] == 2


def test_failing_worker_does_not_block_a_clean_done_worker(tmp_path, capsys):
    # guard: only violations are round-wide, a bad status stays the worker's own
    recs = [run_rec("w1", True), run_rec("w2", True),
            parallel("d1", [worker("w1"), worker("w2", "failed")])]
    assert builder(tmp_path, recs, capsys)["verified_passed"] == 1


def test_violation_in_a_sequential_delegation_stays_per_entry(tmp_path, capsys):
    # guard: not parallel (mode auto, distinct round indexes), so no round-wide effect
    recs = [run_rec("b1", False), run_rec("b2", False),
            deleg("d1", [entry("b1"), entry("b2", violations=VIOL)])]
    assert builder(tmp_path, recs, capsys)["verified_passed"] == 1


def test_shared_round_index_makes_a_delegation_parallel(tmp_path, capsys):
    # ASSUMPTION: the record carries the index as "round" or "round_index" on each entry.
    def at(e: dict, n: int) -> dict:
        e["round"] = n
        e["round_index"] = n
        return e

    recs = [run_rec("w1", True), run_rec("w2", True),
            deleg("d1", [at(worker("w1"), 1), at(worker("w2", violations=VIOL), 1)])]
    assert builder(tmp_path, recs, capsys)["verified_passed"] == 0


# ---- item 6: worked --------------------------------------------------------------------

def _dead(rid: str, *, turns: int = 0, tool_calls: Any = 0, output: int = 0,
          provider: str = "glm", finish: str = "refused") -> dict:
    rec = run_rec(rid, None, provider, turns=turns, finish=finish, state="failed")
    rec["usage"]["output"] = output
    rec["tool_calls"] = tool_calls
    return rec


def _one(tmp_path, capsys, dead: dict, status: str = "backend_error") -> dict:
    recs = [dead, run_rec("ok", True),
            deleg("d1", [entry(dead["run_id"], None, status), entry("ok")])]
    return builder(tmp_path, recs, capsys)


def test_all_zero_is_never_worked(tmp_path, capsys):
    # guard
    b = _one(tmp_path, capsys, _dead("n1"))
    assert b["never_worked"] == 1 and b["runs"] == 1


@pytest.mark.parametrize("field,kw", [
    ("tool_calls", {"tool_calls": 1}),
    ("output", {"output": 5}),
    ("turns", {"turns": 1}),
])
@pytest.mark.parametrize("finish", ["refused", "auth", "no_lane", "backend_error"])
def test_any_one_sign_of_work_keeps_the_run_in_runs(tmp_path, capsys, field, kw, finish):
    b = _one(tmp_path, capsys, _dead("n1", finish=finish, **kw))
    assert b["never_worked"] == 0, field
    assert b["runs"] == 2 and b["by_provider"]["glm"]["runs"] == 2


@pytest.mark.parametrize("kw", [{"tool_calls": 3}, {"output": 9}])
def test_worked_run_with_backend_error_status_stays_in_runs_per_provider(
        tmp_path, capsys, kw):
    b = _one(tmp_path, capsys, _dead("n1", provider="omlx", finish="completed", **kw))
    assert b["never_worked"] == 0
    assert b["by_provider"]["omlx"]["runs"] == 1
    assert b["by_provider"]["omlx"].get("never_worked", 0) == 0


def test_unusable_tool_calls_is_not_work(tmp_path, capsys):
    b = _one(tmp_path, capsys, _dead("n1", tool_calls=None))
    assert b["never_worked"] == 1 and b["runs"] == 1


def test_negative_tool_calls_counts_as_worked(tmp_path, capsys):
    # G1l item 4 (S138): a negative tool_calls is worked, never "never worked".
    b = _one(tmp_path, capsys, _dead("n1", tool_calls=-1))
    assert b["never_worked"] == 0 and b["runs"] == 2


def test_non_numeric_tool_calls_is_unresolved(tmp_path, capsys):
    # G1l item 4 (S138): non-numeric tool_calls makes the run unresolved, not never_worked.
    b = _one(tmp_path, capsys, _dead("n1", tool_calls="x"))
    assert b["never_worked"] == 0 and b["runs"] == 2
    assert b["unresolved"] == 1 and b["verified_passed"] == 1


# ---- item 7: status_source and pre-S132 parallel rounds --------------------------------

def _block(rid: str) -> dict:
    return {"run_id": rid, "provider": "glm", "model": "m",
            "usage": {"input": 1, "output": 1, "cache_read": 0, "cache_write": 0, "turns": 2},
            "credits": None, "cost": {"provider_usd": 0.0, "counterfactual_usd": 0.0}}


def test_parallel_worker_entries_carry_status_source_worker():
    from subagent.loop import loop

    result = {"status": "partial", "tasks": [{"name": "a", "status": "done"},
                                             {"name": "b", "status": "failed"}],
              "tests": PASS, "seconds": 1}
    rounds = loop._delegation_rounds(result, [_block("w-a"), _block("w-b")])
    assert [r["status_source"] for r in rounds] == ["worker", "worker"]


def test_status_source_is_additive_only():
    from subagent.loop import loop

    result = {"status": "partial", "tasks": [{"name": "a", "status": "done"},
                                             {"name": "b", "status": "failed"}],
              "tests": PASS, "seconds": 1, "tier": "easy", "violations": VIOL}
    rounds = loop._delegation_rounds(result, [_block("w-a"), _block("w-b")])
    base = {"run_id", "provider", "model", "tier", "status", "guard", "violations", "tests",
            "seconds", "usage", "credits", "cost"}
    for r in rounds:
        assert set(r) == base | {"status_source"}
        assert r["tests"] == PASS and r["violations"] == VIOL and r["tier"] == "easy"


def test_single_worker_round_has_no_status_source():
    # ASSUMPTION: the key is written on parallel worker entries only.
    from subagent.loop import loop

    result = {"status": "tests_failed", "tests": FAIL, "seconds": 1}
    rounds = loop._delegation_rounds(result, [_block("r1")])
    assert "status_source" not in rounds[0] and rounds[0]["status"] == "tests_failed"


def test_pre_s132_parallel_entries_are_not_passed_and_counted(tmp_path, capsys):
    recs = [run_rec("w1", True), run_rec("w2", True, "omlx"), run_rec("w3", True),
            parallel("d1", [worker("w1", source=None),
                            worker("w2", source=None, provider="omlx"),
                            worker("w3")])]
    b = builder(tmp_path, recs, capsys)
    assert b["runs"] == 3 and b["verified_passed"] == 1
    assert b["unjudgeable_pre_s132"] == 2
    assert b["by_provider"]["glm"]["unjudgeable_pre_s132"] == 1
    assert b["by_provider"]["omlx"]["unjudgeable_pre_s132"] == 1
    assert b["by_provider"]["omlx"]["verified_passed"] == 0


def test_pre_s132_entry_with_other_status_source_value_is_not_judged(tmp_path, capsys):
    recs = [run_rec("w1", True), run_rec("w2", True),
            parallel("d1", [worker("w1"), worker("w2", source="round")])]
    b = builder(tmp_path, recs, capsys)
    assert b["verified_passed"] == 1 and b["unjudgeable_pre_s132"] == 1


def test_non_parallel_entries_without_status_source_are_judged_and_not_counted(
        tmp_path, capsys):
    # guard for the zero case: judged normally, nothing unjudgeable
    recs = [run_rec("b1", False), run_rec("b2", False),
            deleg("d1", [entry("b1"), entry("b2", FAIL)])]
    b = builder(tmp_path, recs, capsys)
    assert b["verified_passed"] == 1
    assert b.get("unjudgeable_pre_s132", 0) == 0
    assert b["by_provider"]["glm"].get("unjudgeable_pre_s132", 0) == 0


def test_all_judgeable_parallel_round_has_zero_unjudgeable(tmp_path, capsys):
    recs = [run_rec("w1", False), run_rec("w2", False),
            parallel("d1", [worker("w1"), worker("w2")])]
    b = builder(tmp_path, recs, capsys)
    assert b["verified_passed"] == 2
    assert b.get("unjudgeable_pre_s132", 0) == 0
    assert "unjudgeable_pre_s132" not in b["by_provider"]["glm"]


def test_shared_round_index_without_status_source_is_pre_s132(tmp_path, capsys):
    # ASSUMPTION: as in test_shared_round_index_makes_a_delegation_parallel
    def at(e: dict) -> dict:
        e["round"] = 1
        e["round_index"] = 1
        return e

    recs = [run_rec("w1", True), run_rec("w2", True),
            deleg("d1", [at(worker("w1", source=None)), at(worker("w2", source=None))])]
    b = builder(tmp_path, recs, capsys)
    assert b["verified_passed"] == 0 and b["unjudgeable_pre_s132"] == 2


# ---- item 8: corrupt types never crash -------------------------------------------------

@pytest.mark.parametrize("bad", [["refused"], {"a": 1}, 7, True])
def test_non_string_finish_reason_does_not_crash_or_pass(tmp_path, capsys, bad):
    rec = run_rec("b1", True, turns=0, finish="x", state="failed")
    rec["finish_reason"] = bad
    b = builder(tmp_path, [rec, deleg("d1", [entry("b1")])], capsys)
    assert b["verified_passed"] == 0
    assert b["runs"] + b["never_worked"] == 1


@pytest.mark.parametrize("bad", [["refused"], {"a": 1}, 7])
def test_non_string_finish_reason_with_turns_does_not_pass_a_failing_run(
        tmp_path, capsys, bad):
    rec = run_rec("b1", True, turns=3)
    rec["finish_reason"] = bad
    b = builder(tmp_path, [rec, deleg("d1", [entry("b1", FAIL)])], capsys)
    assert b["runs"] == 1 and b["verified_passed"] == 0


@pytest.mark.parametrize("bad", [["done"], {"s": "done"}, 5])
def test_non_string_entry_status_does_not_crash_or_pass_in_every_shape(
        tmp_path, capsys, bad):
    recs = [run_rec("b1", True), run_rec("w1", True), run_rec("w2", True),
            deleg("d1", [entry("b1", PASS, bad)]),
            parallel("d2", [worker("w1", bad), worker("w2")])]
    b = builder(tmp_path, recs, capsys)
    assert b["runs"] == 3 and b["verified_passed"] == 1
