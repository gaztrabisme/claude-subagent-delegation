"""G1l (S138): round_index, own-status stamp, unjudgeable shown, invalid usage. See SPEC.md.

Interface assumption (the builder must match it): ``loop._delegation_rounds(result, blocks,
round_index=N)`` takes the round number as the keyword ``round_index`` and stamps it on every
entry it returns. Tests marked "guard" pass on the current code as well.
"""

from __future__ import annotations

import json
from typing import Any

import pytest

from subagent import report
from subagent.loop import loop

from ..g1k.test_c_builder_counting import parallel, worker  # noqa: F401
from ..rr12_t3.test_counting_rules import (  # noqa: F401
    FAIL,
    PASS,
    builder,
    deleg,
    entry,
    run_rec,
    settings_env,
)
from ..rr12_t3_loop.test_worker_status import block
from ..rr12_t3_loop.test_worker_status import parallel as loop_parallel

TESTS = {"passed": True, "cmd": "t", "counts": {"total": 2, "passed": 2, "failed": 0}}


def seq_result(status: str = "done") -> dict:
    return {"status": status, "tests": TESTS, "seconds": 3}


# ---- item 1: round_index written by the loop ------------------------------------------

def test_sequential_round_entries_carry_round_index():
    rounds = loop._delegation_rounds(seq_result(), [block("r1")], round_index=3)
    assert len(rounds) == 1 and rounds[0]["round_index"] == 3
    assert isinstance(rounds[0]["round_index"], int)


@pytest.mark.parametrize("n", [1, 2, 5])
def test_each_sequential_round_gets_its_own_index(n):
    rounds = loop._delegation_rounds(seq_result(), [block("r")], round_index=n)
    assert rounds[0]["round_index"] == n


def test_parallel_workers_of_one_round_share_the_index():
    result, blocks = loop_parallel("partial", ["done", "failed", "done"])
    rounds = loop._delegation_rounds(result, blocks, round_index=2)
    assert [r["round_index"] for r in rounds] == [2, 2, 2]


def test_round_index_does_not_change_other_fields():
    # guard-like: other keys keep their values
    result, blocks = loop_parallel("partial", ["done", "failed"])
    rounds = loop._delegation_rounds(result, blocks, round_index=1)
    assert [r["status"] for r in rounds] == ["done", "failed"]
    assert all(r["tests"] == result["tests"] and r["seconds"] == 5 for r in rounds)


# ---- item 1: detection in report.py ---------------------------------------------------

def with_index(e: dict, n: Any) -> dict:
    e["round_index"] = n
    return e


def test_shared_round_index_without_mode_is_parallel_and_uses_own_status(tmp_path, capsys):
    # guard: the report already reads round_index first
    recs = [run_rec("w1", True), run_rec("w2", True),
            deleg("d1", [with_index(worker("w1", "done"), 1),
                         with_index(worker("w2", "failed"), 1)])]
    b = builder(tmp_path, recs, capsys)
    assert b["runs"] == 2 and b["verified_passed"] == 1


def test_distinct_round_indexes_are_sequential(tmp_path, capsys):
    # entries without status_source in different rounds stay judgeable (fails on base: no key)
    recs = [run_rec("a", True), run_rec("b", True),
            deleg("d1", [with_index(entry("a", PASS), 1), with_index(entry("b", PASS), 2)])]
    b = builder(tmp_path, recs, capsys)
    assert b["verified_passed"] == 2
    assert b["unjudgeable_pre_s132"] == 0


def test_shared_round_index_entries_without_status_source_are_unjudgeable(tmp_path, capsys):
    recs = [run_rec("w1", True), run_rec("w2", True),
            deleg("d1", [with_index(entry("w1", PASS), 1), with_index(entry("w2", PASS), 1)])]
    b = builder(tmp_path, recs, capsys)
    assert b["verified_passed"] == 0
    assert b["unjudgeable_pre_s132"] == 2


def test_old_records_two_runs_sharing_round_are_parallel_and_unjudgeable(tmp_path, capsys):
    # no round_index; two distinct runs carry the same `round`
    def old(rid):
        e = entry(rid, PASS)
        e["round"] = 1
        return e
    recs = [run_rec("w1", True), run_rec("w2", True), deleg("d1", [old("w1"), old("w2")])]
    b = builder(tmp_path, recs, capsys)
    assert b["verified_passed"] == 0
    assert b["unjudgeable_pre_s132"] == 2


def test_old_records_two_runs_sharing_round_with_worker_status_are_judged(tmp_path, capsys):
    # guard
    def old(rid, status):
        e = worker(rid, status)
        e["round"] = 1
        return e
    recs = [run_rec("w1", True), run_rec("w2", True),
            deleg("d1", [old("w1", "done"), old("w2", "failed")])]
    b = builder(tmp_path, recs, capsys)
    assert b["runs"] == 2 and b["verified_passed"] == 1


def test_old_records_one_run_with_two_entries_in_the_same_round_is_not_parallel(tmp_path, capsys):
    # the same run twice is not "more than one run": sequential, judgeable
    def old():
        e = entry("w1", PASS)
        e["round"] = 1
        return e
    recs = [run_rec("w1", True), deleg("d1", [old(), old()])]
    b = builder(tmp_path, recs, capsys)
    assert b["verified_passed"] == 1
    assert b["unjudgeable_pre_s132"] == 0


def test_old_records_distinct_rounds_stay_sequential(tmp_path, capsys):
    # guard
    def old(rid, n):
        e = entry(rid, PASS)
        e["round"] = n
        return e
    recs = [run_rec("a", True), run_rec("b", True), deleg("d1", [old("a", 1), old("b", 2)])]
    assert builder(tmp_path, recs, capsys)["verified_passed"] == 2


def test_mode_parallel_entries_without_status_source_are_unjudgeable(tmp_path, capsys):
    # guard for the existing rule, now also counted
    recs = [run_rec("w1", True), run_rec("w2", True),
            parallel("d1", [entry("w1", PASS), entry("w2", PASS)])]
    b = builder(tmp_path, recs, capsys)
    assert b["verified_passed"] == 0 and b["unjudgeable_pre_s132"] == 2


# ---- item 2: status_source only for the worker's own status ---------------------------

def test_status_source_stamped_on_entries_with_own_status():
    result, blocks = loop_parallel("partial", ["done", "failed"])
    rounds = loop._delegation_rounds(result, blocks, round_index=1)
    assert [r.get("status_source") for r in rounds] == ["worker", "worker"]


def test_fallback_entry_in_a_parallel_round_has_no_status_source():
    # block "w-z" names a task that has no entry in tasks: it falls back to the round status
    result, blocks = loop_parallel("partial", ["done", "failed"])
    odd = block("w-z")
    odd["task"] = "zzz"
    blocks = [dict(blocks[0], task="a"), dict(blocks[1], task="b"), odd]
    rounds = loop._delegation_rounds(result, blocks, round_index=1)
    assert [r["run_id"] for r in rounds] == ["w-a", "w-b", "w-z"]
    assert rounds[0].get("status_source") == "worker"
    assert rounds[1].get("status_source") == "worker"
    assert "status_source" not in rounds[2]
    assert rounds[2]["status"] == "partial"


def test_single_worker_round_has_no_status_source():
    # guard
    rounds = loop._delegation_rounds(seq_result(), [block("r1")], round_index=1)
    assert "status_source" not in rounds[0]


def test_fallback_entry_without_status_source_is_unjudgeable_in_report(tmp_path, capsys):
    recs = [run_rec("w1", True), run_rec("w2", True),
            deleg("d1", [with_index(worker("w1", "done"), 1),
                         with_index(worker("w2", "done", source=None), 1)])]
    b = builder(tmp_path, recs, capsys)
    assert b["verified_passed"] == 1 and b["unjudgeable_pre_s132"] == 1


# ---- item 3: unjudgeable always shown ------------------------------------------------

def test_unjudgeable_key_present_and_zero_without_parallel_runs(tmp_path, capsys):
    recs = [run_rec("b1", True), deleg("d1", [entry("b1", PASS)])]
    b = builder(tmp_path, recs, capsys)
    assert b["unjudgeable_pre_s132"] == 0


def test_unjudgeable_key_present_with_no_builder_runs(tmp_path, capsys):
    b = builder(tmp_path, [run_rec("x1", True)], capsys)
    assert b["unjudgeable_pre_s132"] == 0


def test_per_provider_key_only_above_zero(tmp_path, capsys):
    recs = [run_rec("w1", True, "glm"), run_rec("w2", True, "omlx"), run_rec("s1", True, "glm"),
            parallel("d1", [entry("w1", PASS), entry("w2", PASS)]),
            deleg("d2", [entry("s1", PASS)])]
    b = builder(tmp_path, recs, capsys)
    assert b["unjudgeable_pre_s132"] == 2
    assert b["by_provider"]["omlx"]["unjudgeable_pre_s132"] == 1
    assert b["by_provider"]["glm"]["unjudgeable_pre_s132"] == 1


def test_per_provider_key_absent_when_zero(tmp_path, capsys):
    # guard: matches the locked exact by_provider dicts
    recs = [run_rec("b1", True), deleg("d1", [entry("b1", PASS)])]
    b = builder(tmp_path, recs, capsys)
    assert "unjudgeable_pre_s132" not in b["by_provider"]["glm"]


def _unjudgeable_trace(tmp_path):
    recs = [run_rec("w1", True, "glm"), run_rec("w2", True, "omlx"),
            parallel("d1", [entry("w1", PASS), entry("w2", PASS)])]
    trace = tmp_path / "t.jsonl"
    trace.write_text("".join(json.dumps(r) + "\n" for r in recs), encoding="utf-8")
    return trace


def test_text_report_builder_line_shows_the_count(tmp_path, capsys):
    assert report.main(["--trace", str(_unjudgeable_trace(tmp_path))]) == 0
    lines = capsys.readouterr().out.splitlines()
    line = next(ln for ln in lines if ln.startswith("builder runs:"))
    assert "unjudgeable" in line and "2" in line.split("verified", 1)[1]


def test_text_report_builder_line_is_unchanged_when_zero(tmp_path, capsys):
    # guard: the locked g1 tests compare this line exactly
    trace = tmp_path / "t.jsonl"
    trace.write_text("".join(json.dumps(r) + "\n" for r in
                             [run_rec("b1", True), deleg("d1", [entry("b1", PASS)])]),
                     encoding="utf-8")
    assert report.main(["--trace", str(trace)]) == 0
    assert "builder runs: 1 of 1 verified (100.0%)" in capsys.readouterr().out.splitlines()


def test_builder_line_function_shows_unjudgeable():
    line = report._builder_line({"builder": {"runs": 2, "verified_passed": 0, "pass_rate": 0.0,
                                             "unjudgeable_pre_s132": 2}})
    assert line.startswith("builder runs: 0 of 2 verified")
    assert "unjudgeable" in line


def test_html_template_renders_unjudgeable():
    # the dashboard script reads the key from run_roles.builder and shows it
    assert "unjudgeable_pre_s132" in report.TEMPLATE.read_text(encoding="utf-8")


def test_html_report_embeds_the_count(tmp_path, capsys):
    out = tmp_path / "r.html"
    assert report.main(["--trace", str(_unjudgeable_trace(tmp_path)), "--html", str(out)]) == 0
    html = out.read_text(encoding="utf-8")
    assert '"unjudgeable_pre_s132": 2' in html


# ---- item 4: invalid usage ------------------------------------------------------------

@pytest.mark.parametrize("kw", [{"turns": -1, "output": 0}, {"turns": 0, "output": -5}])
def test_negative_turns_or_output_count_as_worked(tmp_path, capsys, kw):
    recs = [run_rec("b1", False, finish="refused", state="failed", **kw),
            deleg("d1", [entry("b1", FAIL, "failed")])]
    b = builder(tmp_path, recs, capsys)
    assert b["runs"] == 1 and b["never_worked"] == 0


def test_negative_tool_calls_count_as_worked(tmp_path, capsys):
    r = run_rec("b1", False, turns=0, output=0, finish="refused", state="failed")
    r["tool_calls"] = -2
    recs = [r, deleg("d1", [entry("b1", FAIL, "failed")])]
    b = builder(tmp_path, recs, capsys)
    assert b["runs"] == 1 and b["never_worked"] == 0


def test_zero_everything_still_never_worked(tmp_path, capsys):
    # guard
    recs = [run_rec("b1", None, turns=0, output=0, finish="refused", state="failed"),
            deleg("d1", [entry("b1", None, "backend_error")])]
    b = builder(tmp_path, recs, capsys)
    assert b["runs"] == 0 and b["never_worked"] == 1


@pytest.mark.parametrize("field", ["output", "turns", "tool_calls"])
@pytest.mark.parametrize("bad", ["abc", "", [1], {"a": 1}])
def test_non_numeric_usage_makes_the_run_unresolved_without_crashing(
        tmp_path, capsys, field, bad):
    r = run_rec("b1", True)
    if field == "tool_calls":
        r["tool_calls"] = bad
    else:
        r["usage"][field] = bad
    good = run_rec("b2", True)
    recs = [r, good, deleg("d1", [entry("b1", PASS), entry("b2", PASS)])]
    b = builder(tmp_path, recs, capsys)
    assert b["runs"] == 2
    assert b["unresolved"] == 1
    assert b["verified_passed"] == 1
    assert b["pass_rate_resolved"] == 1.0


def test_non_numeric_usage_does_not_crash_the_text_and_html_reports(tmp_path, capsys):
    r = run_rec("b1", True)
    r["usage"]["output"] = "lots"
    trace = tmp_path / "t.jsonl"
    trace.write_text("".join(json.dumps(x) + "\n" for x in
                             [r, deleg("d1", [entry("b1", PASS)])]), encoding="utf-8")
    assert report.main(["--trace", str(trace)]) == 0
    assert report.main(["--trace", str(trace), "--html", str(tmp_path / "o.html")]) == 0


def test_numeric_usage_unaffected(tmp_path, capsys):
    # guard
    recs = [run_rec("b1", True), deleg("d1", [entry("b1", PASS)])]
    b = builder(tmp_path, recs, capsys)
    assert b["verified_passed"] == 1 and b["unresolved"] == 0
