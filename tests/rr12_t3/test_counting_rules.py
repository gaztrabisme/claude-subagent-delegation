"""RR-12 T3 (S131): how run_roles.builder counts verified runs. See SPEC.md.

Fixture assumptions (shapes follow loop._delegation_rounds): a run record carries
``finish_reason`` and ``usage.turns``; each rounds[] entry carries ``status``,
``violations`` and ``tests``. In a parallel round every worker's entry holds the
merged suite ``tests`` and that worker's own ``status``.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from subagent import report

CONFIG = """\
[providers.glm]
driver = "claude"
model = "glm-5.3-flash[1m]"
vendor = "zai"

[providers.omlx]
driver = "claude"
model = "qwen-local"
"""

PASS = {"passed": True, "cmd": "uv run pytest -q",
        "counts": {"total": 10, "passed": 10, "failed": 0, "skipped": 0}}
FAIL = {"passed": False, "cmd": "uv run pytest -q",
        "counts": {"total": 10, "passed": 9, "failed": 1, "skipped": 0}}
NEVER = ["refused", "auth", "no_lane", "backend_error"]
_ABSENT = object()


@pytest.fixture(autouse=True)
def settings_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg"))
    cfg = tmp_path / "config.toml"
    cfg.write_text(CONFIG, encoding="utf-8")
    monkeypatch.setenv("SUBAGENT_CONFIG", str(cfg))


def run_rec(rid: str, vp: Any = True, provider: str = "glm", *, turns: int = 3,
            finish: str = "completed", state: str = "completed") -> dict:
    rec = {
        "schema": 3, "ts": 1789700100.0, "kind": "run", "run_id": rid, "agent_id": "a-" + rid,
        "session_id": "s", "model": "m", "lane": provider, "provider": provider,
        "driver": "claude", "state": state, "finish_reason": finish,
        "usage": {"input": 10, "output": 5, "cache_read": 0, "cache_write": 0, "turns": turns},
    }
    if vp is not _ABSENT:
        rec["verification_passed"] = vp
    return rec


def entry(rid: str, tests: Any = PASS, status: Any = "done", violations: Any = None) -> dict:
    return {"run_id": rid, "provider": "glm", "status": status, "violations": violations,
            "tests": tests}


def deleg(did: str, rounds: list[dict], vpass: Any = False, ts: float = 1789700400.0) -> dict:
    return {
        "schema": 3, "ts": ts, "kind": "delegation", "delegation_id": did,
        "bench_run_id": "b", "orchestrator": {"harness": "cli", "model": "x"},
        "mode": "auto", "status": "done", "stopped_because": None,
        "rounds": rounds, "reviews": [], "verified_pass": vpass,
    }


def builder(tmp_path: Path, records: list[dict], capsys) -> dict:
    trace = tmp_path / "t.jsonl"
    trace.write_text("".join(json.dumps(r) + "\n" for r in records), encoding="utf-8")
    assert report.main(["--trace", str(trace), "--json"]) == 0
    return json.loads(capsys.readouterr().out)["run_roles"]["builder"]


# ---- rule 1: never worked ------------------------------------------------------------

@pytest.mark.parametrize("reason", NEVER)
def test_never_worked_is_out_of_runs_and_counted(tmp_path, capsys, reason):
    recs = [run_rec("b1", None, turns=0, finish=reason, state="failed"),
            run_rec("b2", True),
            deleg("d1", [entry("b1", None, "backend_error"), entry("b2")])]
    b = builder(tmp_path, recs, capsys)
    assert b["runs"] == 1 and b["verified_passed"] == 1
    assert b["never_worked"] == 1
    assert b["pass_rate"] == 1.0


@pytest.mark.parametrize("reason", NEVER)
def test_never_worked_not_credited_to_provider_even_with_passing_round_tests(
        tmp_path, capsys, reason):
    # the round's tests were copied onto the dead attempt's entry (real loop shape)
    recs = [run_rec("b1", None, "omlx", turns=0, finish=reason, state="failed"),
            run_rec("b2", True, "glm"),
            deleg("d1", [entry("b1", PASS, "done"), entry("b2", PASS, "done")])]
    b = builder(tmp_path, recs, capsys)
    assert b["runs"] == 1 and b["verified_passed"] == 1
    assert b["by_provider"]["glm"]["runs"] == 1
    assert b["by_provider"]["glm"]["verified_passed"] == 1
    omlx = b["by_provider"].get("omlx", {})
    assert omlx.get("runs", 0) == 0 and omlx.get("verified_passed", 0) == 0
    assert omlx["never_worked"] == 1
    assert b["never_worked"] == 1


def test_never_worked_counts_per_provider_and_overall(tmp_path, capsys):
    recs = [run_rec("n1", None, "glm", turns=0, finish="refused", state="failed"),
            run_rec("n2", None, "glm", turns=0, finish="no_lane", state="failed"),
            run_rec("n3", None, "omlx", turns=0, finish="auth", state="failed"),
            run_rec("b1", True, "glm"),
            deleg("d1", [entry("n1", None, "backend_error"), entry("n2", None, "backend_error"),
                         entry("n3", None, "backend_error"), entry("b1")])]
    b = builder(tmp_path, recs, capsys)
    assert b["never_worked"] == 3
    assert b["by_provider"]["glm"]["never_worked"] == 2
    assert b["by_provider"]["omlx"]["never_worked"] == 1
    assert b["runs"] == 1


def test_round_status_backend_error_with_zero_turns_is_never_worked(tmp_path, capsys):
    # finish_reason is some other value; the round status marks it
    recs = [run_rec("b1", None, turns=0, finish="error", state="failed"),
            run_rec("b2", True),
            deleg("d1", [entry("b1", None, "backend_error"), entry("b2")])]
    b = builder(tmp_path, recs, capsys)
    assert b["never_worked"] == 1 and b["runs"] == 1


@pytest.mark.parametrize("reason", NEVER)
def test_same_finish_reason_with_turns_still_counts(tmp_path, capsys, reason):
    recs = [run_rec("b1", False, turns=2, finish=reason, state="failed"),
            deleg("d1", [entry("b1", FAIL, "failed")])]
    b = builder(tmp_path, recs, capsys)
    assert b["runs"] == 1 and b["verified_passed"] == 0
    assert b["never_worked"] == 0


def test_never_worked_is_not_unresolved(tmp_path, capsys):
    recs = [run_rec("n1", None, turns=0, finish="refused", state="failed"),
            deleg("d1", [entry("n1", None, "backend_error")])]
    b = builder(tmp_path, recs, capsys)
    assert b["runs"] == 0 and b["unresolved"] == 0
    assert b["pass_rate"] is None and b["pass_rate_resolved"] is None


# ---- rule 2: violations --------------------------------------------------------------

@pytest.mark.parametrize("vp", [True, False, None])
def test_violated_tests_status_is_never_a_pass(tmp_path, capsys, vp):
    recs = [run_rec("b1", vp),
            deleg("d1", [entry("b1", PASS, "violated_tests")])]
    b = builder(tmp_path, recs, capsys)
    assert b["runs"] == 1 and b["verified_passed"] == 0


def test_violated_tests_beats_the_delegation_lift(tmp_path, capsys):
    recs = [run_rec("b1", False),
            deleg("d1", [entry("b1", None, "violated_tests")], vpass=True)]
    b = builder(tmp_path, recs, capsys)
    assert b["verified_passed"] == 0


@pytest.mark.parametrize("tests", [PASS, None])
def test_non_empty_violations_is_never_a_pass(tmp_path, capsys, tests):
    viol = [{"file": "tests/test_a.py", "change": "modified"}]
    recs = [run_rec("b1", True),
            deleg("d1", [entry("b1", tests, "done", viol)])]
    b = builder(tmp_path, recs, capsys)
    assert b["runs"] == 1 and b["verified_passed"] == 0


@pytest.mark.parametrize("violations", [None, []])
def test_empty_or_null_violations_do_not_block(tmp_path, capsys, violations):
    # guard: passes on the current code as well
    recs = [run_rec("b1", True), deleg("d1", [entry("b1", PASS, "done", violations)])]
    assert builder(tmp_path, recs, capsys)["verified_passed"] == 1


def test_violation_run_stays_in_denominator_of_pass_rate(tmp_path, capsys):
    recs = [run_rec("b1", True), run_rec("b2", True),
            deleg("d1", [entry("b1", PASS, "violated_tests"), entry("b2")])]
    b = builder(tmp_path, recs, capsys)
    assert b["runs"] == 2 and b["verified_passed"] == 1 and b["pass_rate"] == 0.5


# ---- rule 3: parallel ----------------------------------------------------------------

@pytest.mark.parametrize("own", ["failed", "no_report", "backend_error", "timeout"])
def test_parallel_worker_with_bad_own_status_not_credited(tmp_path, capsys, own):
    recs = [run_rec("w1", True), run_rec("w2", True, "omlx"),
            deleg("d1", [entry("w1", PASS, "done"), entry("w2", PASS, own)])]
    b = builder(tmp_path, recs, capsys)
    assert b["runs"] == 2 and b["verified_passed"] == 1
    assert b["by_provider"]["glm"]["verified_passed"] == 1
    assert b["by_provider"]["omlx"]["runs"] == 1
    assert b["by_provider"]["omlx"]["verified_passed"] == 0


def test_parallel_done_workers_with_passing_suite_are_credited(tmp_path, capsys):
    # guard: passes on the current code as well
    recs = [run_rec("w1", False), run_rec("w2", False, "omlx"),
            deleg("d1", [entry("w1", PASS, "done"), entry("w2", PASS, "done")])]
    b = builder(tmp_path, recs, capsys)
    assert b["runs"] == 2 and b["verified_passed"] == 2


def test_parallel_done_worker_with_failing_suite_is_not_credited(tmp_path, capsys):
    # guard: passes on the current code as well
    recs = [run_rec("w1", True), run_rec("w2", True),
            deleg("d1", [entry("w1", FAIL, "done"), entry("w2", FAIL, "done")])]
    assert builder(tmp_path, recs, capsys)["verified_passed"] == 0


# ---- rule 4: no result ---------------------------------------------------------------

@pytest.mark.parametrize("vp", [None, _ABSENT])
def test_no_result_round_is_in_runs_not_passed_and_unresolved(tmp_path, capsys, vp):
    recs = [run_rec("b1", vp), deleg("d1", [entry("b1", None)])]
    b = builder(tmp_path, recs, capsys)
    assert b["runs"] == 1 and b["verified_passed"] == 0
    assert b["unresolved"] == 1
    assert b["pass_rate"] == 0.0
    assert b["pass_rate_resolved"] is None


def test_pass_rate_resolved_excludes_unresolved(tmp_path, capsys):
    recs = [run_rec("b1", True), run_rec("b2", True), run_rec("b3", True),
            run_rec("u1", None), run_rec("u2", None),
            deleg("d1", [entry("b1"), entry("b2", FAIL), entry("b3", FAIL),
                         entry("u1", None), entry("u2", None)])]
    b = builder(tmp_path, recs, capsys)
    assert b["runs"] == 5 and b["verified_passed"] == 1
    assert b["unresolved"] == 2
    assert b["pass_rate"] == 0.2
    assert b["pass_rate_resolved"] == 0.333  # 1 / (5 - 2)


def test_pass_rate_resolved_rounds_to_three_places(tmp_path, capsys):
    recs = [run_rec(f"b{i}", True) for i in range(3)] + [run_rec("u1", None)]
    rounds = [entry("b0"), entry("b1", FAIL), entry("b2", FAIL), entry("u1", None)]
    b = builder(tmp_path, recs + [deleg("d1", rounds)], capsys)
    assert b["pass_rate_resolved"] == 0.333 and b["unresolved"] == 1


def test_unknowns_never_raise_pass_rate(tmp_path, capsys):
    base = [run_rec("b1", True), run_rec("b2", True),
            deleg("d1", [entry("b1"), entry("b2", FAIL)])]
    plain = builder(tmp_path, base, capsys)
    extra = [run_rec("u1", None), run_rec("u2", None),
             deleg("d2", [entry("u1", None), entry("u2", None)], ts=1789700500.0)]
    more = builder(tmp_path, base + extra, capsys)
    assert plain["pass_rate"] == 0.5
    assert more["pass_rate"] <= plain["pass_rate"]
    assert more["pass_rate"] == 0.25


def test_all_unresolved_gives_null_resolved_rate(tmp_path, capsys):
    recs = [run_rec("u1", None), deleg("d1", [entry("u1", None)])]
    b = builder(tmp_path, recs, capsys)
    assert b["unresolved"] == 1 and b["pass_rate_resolved"] is None


def test_no_unresolved_keys_present_and_equal_headline(tmp_path, capsys):
    recs = [run_rec("b1", True), run_rec("b2", True),
            deleg("d1", [entry("b1"), entry("b2", FAIL)])]
    b = builder(tmp_path, recs, capsys)
    assert b["unresolved"] == 0 and b["never_worked"] == 0
    assert b["pass_rate_resolved"] == b["pass_rate"] == 0.5


def test_run_flag_verdict_resolves_a_round_without_tests(tmp_path, capsys):
    # guard: a run verdict (True or False) is a result; only a missing one is unresolved
    recs = [run_rec("b1", True), run_rec("b2", False),
            deleg("d1", [entry("b1", None), entry("b2", None)])]
    b = builder(tmp_path, recs, capsys)
    assert b["unresolved"] == 0 and b["verified_passed"] == 1
    assert b["pass_rate_resolved"] == 0.5


def test_lift_applies_before_unresolved(tmp_path, capsys):
    recs = [run_rec("b1", None), run_rec("b2", None),
            deleg("d1", [entry("b1", None), entry("b2", None)], vpass=True)]
    b = builder(tmp_path, recs, capsys)
    assert b["runs"] == 2 and b["verified_passed"] == 1  # final round lifted
    assert b["unresolved"] == 1                          # only the non-final one
    assert b["pass_rate_resolved"] == 1.0


def test_unresolved_per_run_not_per_entry(tmp_path, capsys):
    recs = [run_rec("u1", None),
            deleg("d1", [entry("u1", None), entry("u1", None)], ts=1789700400.0),
            deleg("d2", [entry("u1", None)], ts=1789700500.0)]
    b = builder(tmp_path, recs, capsys)
    assert b["runs"] == 1 and b["unresolved"] == 1


# ---- rule 5: final entry -------------------------------------------------------------

def test_fail_then_pass_is_judged_by_final_entry(tmp_path, capsys):
    recs = [run_rec("b1", False),
            deleg("d1", [entry("b1", FAIL)], ts=1789700400.0),
            deleg("d2", [entry("b1", PASS)], ts=1789700500.0)]
    b = builder(tmp_path, recs, capsys)
    assert b["runs"] == 1 and b["verified_passed"] == 1


def test_pass_then_fail_is_judged_by_final_entry(tmp_path, capsys):
    recs = [run_rec("b1", True),
            deleg("d1", [entry("b1", PASS)], ts=1789700400.0),
            deleg("d2", [entry("b1", FAIL)], ts=1789700500.0)]
    b = builder(tmp_path, recs, capsys)
    assert b["runs"] == 1 and b["verified_passed"] == 0


def test_final_entry_within_one_delegation(tmp_path, capsys):
    recs = [run_rec("b1", False),
            deleg("d1", [entry("b1", FAIL), entry("b1", PASS)])]
    assert builder(tmp_path, recs, capsys)["verified_passed"] == 1


def test_final_entry_violation_blocks_even_if_first_passed(tmp_path, capsys):
    recs = [run_rec("b1", True),
            deleg("d1", [entry("b1", PASS), entry("b1", PASS, "violated_tests")])]
    assert builder(tmp_path, recs, capsys)["verified_passed"] == 0


def test_final_entry_unresolved_counts_once(tmp_path, capsys):
    recs = [run_rec("b1", None),
            deleg("d1", [entry("b1", PASS), entry("b1", None)])]
    b = builder(tmp_path, recs, capsys)
    assert b["runs"] == 1 and b["unresolved"] == 1 and b["verified_passed"] == 0


# ---- existing keys keep their meaning -------------------------------------------------

def test_existing_keys_and_clean_run_unchanged(tmp_path, capsys):
    # guard: passes on the current code as well
    recs = [run_rec("b1", True, "glm"), run_rec("b2", True, "omlx"),
            deleg("d1", [entry("b1"), entry("b2", FAIL)])]
    b = builder(tmp_path, recs, capsys)
    assert b["runs"] == 2 and b["verified_passed"] == 1 and b["pass_rate"] == 0.5
    assert b["by_provider"]["glm"]["runs"] == 1
    assert b["by_provider"]["glm"]["verified_passed"] == 1
    assert b["by_provider"]["omlx"]["verified_passed"] == 0
