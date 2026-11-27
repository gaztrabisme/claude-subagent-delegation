"""G1t round 2 section 2 (B2): token and credit totals are unknown on any rejected part."""

from __future__ import annotations

import json
import math
import threading
from types import SimpleNamespace

import pytest

from subagent import report
from subagent.loop import loop
from subagent.telemetry import cost

from ..g1t.helpers import (
    BAD_IDS,
    BAD_VALUES,
    NAN,
    deleg_rec,
    isolate_config,
    load_bench_run,
    provider_block,
    run_rec,
    write_config,
    write_trace,
)

bench_run = load_bench_run()
TOKEN_KEYS = ("input", "output", "cache_read", "cache_write")


@pytest.fixture
def env(tmp_path, monkeypatch):
    isolate_config(monkeypatch, tmp_path)
    path = write_config(tmp_path, provider_block("nat"))
    monkeypatch.setenv("SUBAGENT_CONFIG", str(path))
    return tmp_path


def _build(tmp_path, records):
    return report.build([write_trace(tmp_path, records)], None, None)


# ---- report: provider-row token totals --------------------------------------------


@pytest.mark.parametrize("bad", BAD_VALUES, ids=BAD_IDS)
@pytest.mark.parametrize("key", TOKEN_KEYS)
def test_report_provider_tokens_are_unknown_when_any_run_has_a_rejected_token(env, bad, key):
    good = run_rec("r1", "nat", usage={"input": 10, "output": 5, "cache_read": 2, "cache_write": 1})
    rejected = run_rec("r2", "nat", usage={key: bad})
    (prov,) = _build(env, [good, rejected]).providers
    # usage_invalid is a property of the run, so every token total of the provider is unknown
    for field in ("tokens_in", "tokens_out", "tokens_cache_read", "tokens_cache_write"):
        assert prov[field] is None, field


def test_report_provider_tokens_a_single_rejected_run_is_unknown(env):
    (prov,) = _build(env, [run_rec("r1", "nat", usage={"output": NAN})]).providers
    assert prov["tokens_out"] is None
    assert prov["tokens_in"] is None


def test_guard_report_provider_tokens_absent_or_none_keys_count_zero(env):
    recs = [
        run_rec("r1", "nat", usage={"input": 10, "output": 5}),
        run_rec("r2", "nat", usage={"input": 3, "output": None}),
        run_rec("r3", "nat", usage={}),
    ]
    (prov,) = _build(env, recs).providers
    assert prov["tokens_in"] == 13
    assert prov["tokens_out"] == 5
    assert prov["tokens_cache_read"] == 0
    assert prov["tokens_cache_write"] == 0


def test_guard_report_provider_tokens_numeric_strings_still_count(env):
    recs = [run_rec("r1", "nat", usage={"input": "7"}), run_rec("r2", "nat", usage={"input": 3})]
    (prov,) = _build(env, recs).providers
    assert prov["tokens_in"] == 10


def test_report_a_rejected_run_in_one_provider_does_not_blank_another(env, monkeypatch):
    cfg = write_config(env, provider_block("nat") + provider_block("two"), "two.toml")
    monkeypatch.setenv("SUBAGENT_CONFIG", str(cfg))
    recs = [run_rec("r1", "nat", usage={"input": NAN}), run_rec("r2", "two", usage={"input": 4})]
    by = {p["provider"]: p for p in _build(env, recs).providers}
    assert by["nat"]["tokens_in"] is None
    assert by["two"]["tokens_in"] == 4


# ---- telemetry.cost: lane child_tokens and refusals --------------------------------


def _pricing() -> cost.Pricing:
    return cost.Pricing({"models": {"cf": {"input": 1.0, "output": 1.0}},
                         "counterfactual_model": "cf"})


def _lane(tmp_path, records: list[dict]) -> dict:
    trace = write_trace(tmp_path, records, "cost-trace.jsonl")
    runs = cost.read_traces([trace])
    rows = cost.build_rows(_pricing(), runs, {}, {}, {})
    (lane,) = cost.lane_rows(rows)
    return lane


def _rec(run_id, usage, state="completed"):
    return {"kind": "run", "run_id": run_id, "lane": "glm", "provider": "glm", "ts": 1789700100.0,
            "state": state, "usage": usage}


@pytest.mark.parametrize("bad", BAD_VALUES, ids=BAD_IDS)
@pytest.mark.parametrize("key", TOKEN_KEYS)
def test_lane_child_tokens_are_unknown_when_any_run_has_a_rejected_token(tmp_path, bad, key):
    lane = _lane(tmp_path, [_rec("r1", {"input": 10, "output": 5}), _rec("r2", {key: bad})])
    assert lane["child_tokens"] is None


def test_guard_lane_child_tokens_absent_or_none_keys_count_zero(tmp_path):
    lane = _lane(tmp_path, [_rec("r1", {"input": 10}), _rec("r2", {"output": None, "input": 3}),
                            _rec("r3", {})])
    assert lane["child_tokens"] == 13


@pytest.mark.parametrize("bad", BAD_VALUES, ids=BAD_IDS)
def test_failed_run_with_only_rejected_tokens_is_not_a_refusal(tmp_path, bad):
    lane = _lane(tmp_path, [_rec("r1", {"input": bad, "output": bad}, state="failed")])
    assert lane["refusals"] == 0
    assert lane["child_tokens"] is None


def test_guard_failed_run_with_no_tokens_is_still_a_refusal(tmp_path):
    lane = _lane(tmp_path, [_rec("r1", {}, state="failed"),
                            _rec("r2", {"input": None}, state="failed"),
                            _rec("r3", {"input": 4}, state="failed"),
                            _rec("r4", {}, state="completed")])
    assert lane["refusals"] == 2
    assert lane["child_tokens"] == 4


def test_is_refusal_a_row_flagged_usage_invalid_is_never_a_refusal():
    row = {"state": "failed", "input": 0, "output": 0, "cache_read": 0, "cache_write": 0}
    assert cost._is_refusal(row) is True
    assert cost._is_refusal({**row, "usage_invalid": False}) is True
    assert cost._is_refusal({**row, "usage_invalid": True}) is False
    assert cost._is_refusal({**row, "state": "completed"}) is False


# ---- loop._usage_sum --------------------------------------------------------------

USAGE_FIELDS = ("input", "output", "cache_read", "cache_write", "reasoning")


def test_guard_usage_sum_of_clean_parts_has_int_fields_and_no_invalid_key():
    out = loop._usage_sum([{"input": 3, "output": 2}, {"input": 1, "reasoning": 4}, None, "x"])
    assert out == {"input": 4, "output": 2, "cache_read": 0, "cache_write": 0, "reasoning": 4}
    assert "invalid" not in out
    assert all(type(out[k]) is int for k in USAGE_FIELDS)


@pytest.mark.parametrize("bad", BAD_VALUES, ids=BAD_IDS)
@pytest.mark.parametrize("key", USAGE_FIELDS)
def test_usage_sum_a_rejected_part_counts_zero_and_flags_invalid(bad, key):
    out = loop._usage_sum([{key: 5}, {key: bad}])
    assert out["invalid"] is True
    assert out[key] == 5  # the rejected part counts 0 in its own field
    assert all(type(out[k]) is int for k in USAGE_FIELDS)


def test_usage_sum_rejected_part_leaves_the_other_fields_intact():
    out = loop._usage_sum([{"input": 3, "output": 2}, {"input": NAN, "output": 4}])
    assert out["invalid"] is True
    assert out["input"] == 3
    assert out["output"] == 6


@pytest.mark.parametrize("usage", [{"input": None, "output": 2}, {"output": "7"}, {"input": 2.0}])
def test_guard_usage_sum_absent_none_and_numeric_parts_are_not_invalid(usage):
    assert "invalid" not in loop._usage_sum([usage])


def test_guard_usage_sum_numeric_string_and_float_parts_are_read():
    out = loop._usage_sum([{"input": "7", "output": 2.0}])
    assert out["input"] == 7
    assert out["output"] == 2
    assert type(out["input"]) is int


def test_usage_sum_never_raises_on_non_finite_or_huge_parts():
    for value in (float("inf"), -float("inf"), NAN, 1e308, 10**400, -(10**400), True, "abc"):
        out = loop._usage_sum([{"input": value}, {"input": 1}])
        assert isinstance(out, dict)
        assert all(type(out[k]) is int for k in USAGE_FIELDS)
    out = loop._usage_sum([{"input": 1e308}, {"input": 1e308}])
    assert all(type(out[k]) is int for k in USAGE_FIELDS)


def test_guard_usage_sum_empty_has_zero_ints_and_no_invalid_key():
    assert loop._usage_sum([]) == dict.fromkeys(USAGE_FIELDS, 0)


# ---- readers treat usage_total invalid as unknown tokens --------------------------


GOOD = {"input": 10, "output": 5, "cache_read": 2, "cache_write": 1}


def _tokens_of(env, usage_total):
    recs = [deleg_rec("d1", [("nat", "r1")], usage_total=usage_total)]
    return _build(env, recs).delegations[0]["tokens"]


def test_report_delegation_tokens_with_invalid_true_are_unknown(env):
    assert _tokens_of(env, {**GOOD, "invalid": True}) is None


def test_report_delegation_tokens_with_invalid_true_and_a_total_are_still_unknown(env):
    assert _tokens_of(env, {**GOOD, "total": 18, "invalid": True}) is None


def test_guard_report_delegation_tokens_without_invalid_are_summed(env):
    assert _tokens_of(env, dict(GOOD)) == 18
    assert _tokens_of(env, {**GOOD, "total": 18}) == 18
    assert _tokens_of(env, {**GOOD, "invalid": False}) == 18


def _drec(**kw):
    base = {"kind": "delegation", "rounds": [], "reviews": [],
            "cost_total": {"provider_usd": 0.1, "counterfactual_usd": 0.2}}
    base.update(kw)
    return base


def test_bench_usage_total_invalid_true_makes_every_token_field_none():
    out = bench_run.delegation_fields([_drec(usage_total={**GOOD, "invalid": True})])
    assert out["worker_tokens_in"] is None
    assert out["worker_tokens_out"] is None
    assert out["worker_tokens_cache"] is None


def test_bench_one_invalid_record_among_clean_ones_makes_the_sums_none():
    clean = _drec(usage_total=dict(GOOD))
    bad = _drec(usage_total={**GOOD, "invalid": True})
    for recs in ([clean, bad], [bad, clean]):
        out = bench_run.delegation_fields(recs)
        assert out["worker_tokens_in"] is None
        assert out["worker_tokens_out"] is None
        assert out["worker_tokens_cache"] is None


def test_guard_bench_clean_and_invalid_false_records_still_sum():
    out = bench_run.delegation_fields(
        [_drec(usage_total=dict(GOOD)), _drec(usage_total={**GOOD, "invalid": False})]
    )
    assert out["worker_tokens_in"] == 20
    assert out["worker_tokens_out"] == 10
    assert out["worker_tokens_cache"] == 6


# ---- loop credits_total ------------------------------------------------------------


def _record(*blocks):
    return loop._delegation_record(
        mode="auto", status="done", stopped_because=None, changed_files=None, wall_seconds=1,
        rounds=[], reviews=[], test_writer=None, blocks=list(blocks),
    )


def _block(credits=None, usage=None):
    return {"run_id": "r", "provider": "p", "usage": usage if usage is not None else {},
            "credits": credits, "cost": None}


def test_guard_credits_total_sums_known_parts_rounded():
    assert _record(_block(1.0), _block(2.5))["credits_total"] == 3.5
    assert _record(_block(0.123), _block(0.456))["credits_total"] == 0.58
    assert _record(_block(1.0), _block("2"))["credits_total"] == 3.0


@pytest.mark.parametrize("bad", BAD_VALUES, ids=BAD_IDS)
def test_credits_total_with_a_rejected_part_is_none(bad):
    assert _record(_block(1.0), _block(bad))["credits_total"] is None
    assert _record(_block(bad))["credits_total"] is None


def test_credits_total_overflow_is_none_and_never_raises():
    assert _record(_block(1e308), _block(1e308))["credits_total"] is None


def test_guard_credits_total_absent_or_none_parts_add_nothing():
    assert _record(_block(None), _block(None))["credits_total"] is None
    assert _record()["credits_total"] is None
    assert _record(_block(None), _block(1.5))["credits_total"] == 1.5
    assert _record(_block(0.0))["credits_total"] == 0.0


def test_delegation_record_usage_total_flags_a_rejected_block_usage():
    record = _record(_block(usage={"input": 5}), _block(usage={"input": NAN, "output": 2}))
    assert record["usage_total"]["invalid"] is True
    assert record["usage_total"]["input"] == 5
    assert record["usage_total"]["output"] == 2


def test_guard_delegation_record_usage_total_has_no_invalid_key_when_clean():
    record = _record(_block(usage={"input": 5}), _block(usage={"output": 2}))
    assert "invalid" not in record["usage_total"]


# ---- review credits (loop._run_reviewer, with fake agents) -------------------------


def _review_credits(tmp_path, credits_per_attempt: list):
    """Run `_run_reviewer` over fake agents; return its `worker_credits`.

    Attempt i reports `credits_per_attempt[i]` on its run's usage. The reviewer writes its
    verdict file on the last listed attempt, so a list of two means one retry.
    """
    root = tmp_path / f"reviewed-{len(list(tmp_path.iterdir()))}"
    root.mkdir()
    attempt = {"n": 0}

    class Run:
        def __init__(self, credits):
            self.done = threading.Event()
            self.done.set()
            self.usage = SimpleNamespace(credits=credits, as_dict=lambda: {"input": 1})
            self.state = "completed"
            self.finish_reason = "stop"
            self.run_id = "run-x"
            self.lane = "p"
            self.provider = "p"
            self.cost = None

    class Agent:
        cfg = SimpleNamespace(run_timeout=5)

        def __init__(self):
            self.guard_context = {}

        def delegate(self, text, verification, on_event=None, distill=False):
            n = attempt["n"]
            attempt["n"] += 1
            if n == len(credits_per_attempt) - 1:
                path = root / ".subagent" / "review" / "result.json"
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(json.dumps({"verdict": "ok"}))
            return Run(credits_per_attempt[n])

        def close(self, *args, **kwargs):
            pass

    server = SimpleNamespace(
        registry=SimpleNamespace(create_agent=lambda *a, **k: Agent()),
        settings=SimpleNamespace(guard_secret_env_names=[]),
    )
    result = loop._run_reviewer(root, server, ("p", "m"), "review it", "result.json",
                                "code review", "detail")
    assert result["verdict"] == "ok"
    return result["worker_credits"]


@pytest.mark.parametrize("bad", BAD_VALUES, ids=BAD_IDS)
def test_review_credits_with_a_rejected_value_are_none(tmp_path, bad):
    assert _review_credits(tmp_path, [bad]) is None


@pytest.mark.parametrize("bad", BAD_VALUES, ids=BAD_IDS)
def test_review_credits_with_a_rejected_retry_value_are_none(tmp_path, bad):
    assert _review_credits(tmp_path, [3.0, bad]) is None
    assert _review_credits(tmp_path, [bad, 3.0]) is None


def test_guard_review_credits_known_values_sum_and_absent_values_add_zero(tmp_path):
    assert _review_credits(tmp_path, [1.5]) == 1.5
    assert _review_credits(tmp_path, [1.0, 0.5]) == 1.5
    assert _review_credits(tmp_path, [None, 2.0]) == 2.0
    assert _review_credits(tmp_path, [1.25, None]) == 1.25


def test_guard_review_credits_none_or_zero_stay_none(tmp_path):
    assert _review_credits(tmp_path, [None]) is None
    assert _review_credits(tmp_path, [0.0]) is None


def test_review_credits_overflow_is_none_and_never_raises(tmp_path):
    assert _review_credits(tmp_path, [1e308, 1e308]) is None


# ---- large token counts never raise ------------------------------------------------


def test_guard_cost_lane_child_tokens_with_huge_counts_never_raise():
    base = {"lane": "g", "state": "done", "cache_read": 0, "cache_write": 0, "output": 0,
            "verification_passed": True, "counterfactual_usd": 0.1, "provider_usd": 0.1,
            "net_saving_usd": 0.0, "net_saving_usd_excl_provider": 0.1, "parent_calls": 0,
            "parent_usd": 0.0}
    for big in (10**308, 10**400):
        rows = [dict(base, input=big), dict(base, input=big)]
        (lane,) = cost.lane_rows(rows)
        assert lane["child_tokens"] is None or isinstance(lane["child_tokens"], int)


def test_guard_report_provider_tokens_with_huge_counts_never_raise(env):
    recs = [run_rec("r1", "nat", usage={"input": 1e308}),
            run_rec("r2", "nat", usage={"input": 1e308})]
    (prov,) = _build(env, recs).providers
    assert prov["tokens_in"] is None or (isinstance(prov["tokens_in"], int) and prov["tokens_in"] >= 0)


def test_guard_report_delegation_with_huge_token_parts_never_raises(env):
    big = {"input": 1e308, "output": 1e308, "cache_read": 1e308, "cache_write": 1e308}
    tokens = _tokens_of(env, big)
    assert tokens is None or (isinstance(tokens, int) and math.isfinite(tokens))


def test_guard_bench_with_huge_token_parts_never_raises():
    big = {"input": 1e308, "output": 1e308, "cache_read": 1e308, "cache_write": 1e308}
    out = bench_run.delegation_fields([_drec(usage_total=big), _drec(usage_total=big)])
    assert out["worker_tokens_in"] is None or out["worker_tokens_in"] > 0
