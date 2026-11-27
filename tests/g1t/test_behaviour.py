"""G1t sections 2 and 3: bad amounts are unknown through the public functions."""

from __future__ import annotations

import math
from pathlib import Path
from types import SimpleNamespace

import pytest

from subagent import config, report
from subagent.providers.base import PricingSpec
from subagent.telemetry import cost

from .helpers import (
    BAD_IDS,
    BAD_VALUES,
    INF,
    NAN,
    TS,
    deleg_rec,
    isolate_config,
    load_bench_run,
    provider_block,
    run_rec,
    write_config,
    write_trace,
)

bench_run = load_bench_run()
M = 1_000_000


@pytest.fixture
def env(tmp_path, monkeypatch):
    isolate_config(monkeypatch, tmp_path)
    return tmp_path


def _cfg(tmp_path: Path, monkeypatch, text: str) -> Path:
    path = write_config(tmp_path, text)
    monkeypatch.setenv("SUBAGENT_CONFIG", str(path))
    return path


def _rows(tmp_path: Path, monkeypatch, cfg_text: str, records: list[dict]):
    _cfg(tmp_path, monkeypatch, cfg_text)
    settings = config.load()
    return report._priced_run_rows(settings, records)


def _build(tmp_path: Path, monkeypatch, cfg_text: str, records: list[dict]):
    _cfg(tmp_path, monkeypatch, cfg_text)
    return report.build([write_trace(tmp_path, records)], None, None)


NATIVE_CFG = provider_block("nat")
CREDITS_CFG = provider_block("cred", 'kind = "credits"\nusd_per_credit = 0.01\n')


# ---- cash_usd on a native-usage run ----------------------------------------------


def _native(cash, did="d1"):
    return run_rec("r1", "nat", did=did, native_usage=True, cash_usd=cash)


@pytest.mark.parametrize("bad", BAD_VALUES, ids=BAD_IDS)
def test_native_bad_cash_usd_is_unknown_in_the_run_row(env, monkeypatch, bad):
    rows, *_ = _rows(env, monkeypatch, NATIVE_CFG, [_native(bad)])
    assert rows[0]["provider_usd"] is None


@pytest.mark.parametrize("bad", BAD_VALUES, ids=BAD_IDS)
def test_native_bad_cash_usd_is_unknown_in_the_provider_row(env, monkeypatch, bad):
    rep = _build(env, monkeypatch, NATIVE_CFG, [_native(bad)])
    assert rep.providers[0]["provider_usd"] is None
    assert rep.lanes[0]["provider_usd"] is None


@pytest.mark.parametrize("bad", BAD_VALUES, ids=BAD_IDS)
def test_native_bad_cash_usd_leaves_the_delegation_unknown(env, monkeypatch, bad):
    recs = [deleg_rec("d1", [("nat", "r1")]), _native(bad)]
    rows, deleg, *_ = _rows(env, monkeypatch, NATIVE_CFG, recs)
    assert report.price_delegations(deleg, rows)["d1"] is None
    rep = _build(env, monkeypatch, NATIVE_CFG, recs)
    assert rep.delegations[0]["provider_usd"] is None


def test_native_numeric_string_cash_usd_is_read(env, monkeypatch):
    rows, *_ = _rows(env, monkeypatch, NATIVE_CFG, [_native("0.5")])
    assert rows[0]["provider_usd"] == pytest.approx(0.5)


@pytest.mark.parametrize("cash", [0.0, 0, 0.25])
def test_guard_native_good_cash_usd_is_kept(env, monkeypatch, cash):
    rows, *_ = _rows(env, monkeypatch, NATIVE_CFG, [_native(cash)])
    assert rows[0]["provider_usd"] == pytest.approx(float(cash))


def test_guard_native_zero_cash_is_a_real_zero_not_unknown(env, monkeypatch):
    rows, *_ = _rows(env, monkeypatch, NATIVE_CFG, [_native(0.0)])
    assert rows[0]["provider_usd"] == 0.0


@pytest.mark.parametrize("bad", BAD_VALUES, ids=BAD_IDS)
def test_price_delegations_a_non_finite_or_bad_run_cost_is_unknown(bad):
    d = deleg_rec("d1", [("p", "r1")])
    assert report.price_delegations([d], [{"run_id": "r1", "provider_usd": bad}])["d1"] is None


def test_guard_price_delegations_known_run_costs_sum_and_zero_stays_zero():
    d = deleg_rec("d1", [("p", "r1"), ("p", "r2")])
    rows = [{"run_id": "r1", "provider_usd": 0.0}, {"run_id": "r2", "provider_usd": 0.5}]
    assert report.price_delegations([d], rows)["d1"] == pytest.approx(0.5)
    assert report.price_delegations([d], rows[:1])["d1"] == 0.0


def test_price_delegations_overflowing_run_costs_are_unknown():
    d = deleg_rec("d1", [("p", "r1"), ("p", "r2")])
    rows = [{"run_id": "r1", "provider_usd": 1e308}, {"run_id": "r2", "provider_usd": 1e308}]
    assert report.price_delegations([d], rows)["d1"] is None


# ---- credits ----------------------------------------------------------------------


@pytest.mark.parametrize("bad", BAD_VALUES, ids=BAD_IDS)
def test_credits_priced_run_with_bad_credits_is_unknown_never_zero(env, monkeypatch, bad):
    recs = [run_rec("r1", "cred", usage={"credits": bad})]
    rows, *_ = _rows(env, monkeypatch, CREDITS_CFG, recs)
    assert rows[0]["provider_usd"] is None
    assert rows[0]["provider_usd"] != 0.0


@pytest.mark.parametrize("bad", BAD_VALUES, ids=BAD_IDS)
def test_credits_bad_credits_make_the_provider_sums_unknown(env, monkeypatch, bad):
    recs = [run_rec("r1", "cred", usage={"credits": 5}), run_rec("r2", "cred", usage={"credits": bad})]
    rep = _build(env, monkeypatch, CREDITS_CFG, recs)
    assert rep.providers[0]["provider_usd"] is None
    assert rep.providers[0]["credits"] is None
    assert rep.lanes[0]["provider_usd"] is None


def test_guard_credits_known_credits_are_priced(env, monkeypatch):
    recs = [run_rec("r1", "cred", usage={"credits": 5}), run_rec("r2", "cred", usage={"credits": "3"})]
    rep = _build(env, monkeypatch, CREDITS_CFG, recs)
    assert rep.providers[0]["provider_usd"] == pytest.approx(0.08)
    assert rep.providers[0]["credits"] == pytest.approx(8.0)


@pytest.mark.parametrize("usage", [{}, {"credits": None}])
def test_absent_or_none_credits_still_count_zero(env, monkeypatch, usage):
    rows, *_ = _rows(env, monkeypatch, CREDITS_CFG, [run_rec("r1", "cred", usage=usage)])
    assert rows[0]["provider_usd"] == 0.0
    assert rows[0]["credits"] == 0.0


def _price_run(kind: str, values: dict, credits, usage=None):
    cfg = SimpleNamespace(pricing=PricingSpec(kind=kind, values=values))
    usage = usage or {"input": 10, "output": 10, "cache_read": 0, "cache_write": 0}
    return cost.price_run(usage, credits, cfg, cost.Pricing({}), TS)


@pytest.mark.parametrize("bad", BAD_VALUES, ids=BAD_IDS)
def test_price_run_bad_credits_is_unknown_never_zero(bad):
    out = _price_run("credits", {"usd_per_credit": 0.01}, bad)
    assert out["provider_usd"] is None


@pytest.mark.parametrize("bad", BAD_VALUES, ids=BAD_IDS)
def test_price_run_bad_credit_rate_is_unknown(bad):
    assert _price_run("credits", {"usd_per_credit": bad}, 5)["provider_usd"] is None


def test_guard_price_run_good_credits_and_zero_credits():
    assert _price_run("credits", {"usd_per_credit": 0.01}, 5)["provider_usd"] == pytest.approx(0.05)
    assert _price_run("credits", {"usd_per_credit": 0.01}, 0.0)["provider_usd"] == 0.0


@pytest.mark.parametrize("bad", BAD_VALUES, ids=BAD_IDS)
@pytest.mark.parametrize("which", ["input", "output", "cache_read"])
def test_price_run_per_token_bad_rate_is_unknown(bad, which):
    values = {"input": 2.0, "output": 10.0, "cache_read": 0.5, which: bad}
    assert _price_run("per_token", values, None)["provider_usd"] is None


def test_guard_price_run_per_token_priced_and_zero_rates_are_zero():
    out = _price_run("per_token", {"input": 2.0, "output": 10.0, "cache_read": 0.5}, None)
    assert out["provider_usd"] == pytest.approx((10 * 2.0 + 10 * 10.0) / M)
    free = _price_run("per_token", {"input": 0.0, "output": 0.0, "cache_read": 0.0}, None)
    assert free["provider_usd"] == 0.0


@pytest.mark.parametrize("bad", BAD_VALUES, ids=BAD_IDS)
def test_price_run_local_bad_usd_is_unknown(bad):
    assert _price_run("local", {"usd": bad}, None)["provider_usd"] is None


# ---- provider_costs (config rates over run rows) ----------------------------------


def _row(**kw):
    base = {"lane": "g", "ts": TS, "input": 10, "output": 10, "cache_read": 0, "cache_write": 0}
    base.update(kw)
    return base


@pytest.mark.parametrize("bad", BAD_VALUES, ids=BAD_IDS)
@pytest.mark.parametrize("which", ["input", "output", "cache_read"])
def test_provider_costs_per_token_bad_rate_is_unknown(bad, which):
    spec = {"kind": "per_token", "input": 2.0, "output": 10.0, "cache_read": 0.5, which: bad}
    rows = [_row()]
    cost.provider_costs(None, rows, {"g": spec})
    assert rows[0]["provider_usd"] is None


@pytest.mark.parametrize("bad", BAD_VALUES, ids=BAD_IDS)
def test_provider_costs_flat_and_local_bad_values_are_unknown(bad):
    rows = [_row(), _row()]
    cost.provider_costs(None, rows, {"g": {"kind": "flat_plan", "monthly_usd": bad}})
    assert [r["provider_usd"] for r in rows] == [None, None]
    rows = [_row()]
    cost.provider_costs(None, rows, {"g": {"kind": "local", "usd": bad}})
    assert rows[0]["provider_usd"] is None


def test_guard_provider_costs_good_rates_and_null_marker():
    rows = [_row()]
    cost.provider_costs(None, rows, {"g": {"kind": "per_token", "input": 2.0, "output": 10.0,
                                           "cache_read": 0.5}})
    assert rows[0]["provider_usd"] == pytest.approx((10 * 2.0 + 10 * 10.0) / M)
    rows = [_row()]
    cost.provider_costs(None, rows, {"g": {"kind": "flat_plan", "monthly_usd": "null"}})
    assert rows[0]["provider_usd"] is None
    rows = [_row(), _row()]
    cost.provider_costs(None, rows, {"g": {"kind": "flat_plan", "monthly_usd": 10}})
    assert [r["provider_usd"] for r in rows] == [5.0, 5.0]


# ---- tokens: report ---------------------------------------------------------------


def _tokens_of(env, monkeypatch, usage_total) -> object:
    recs = [deleg_rec("d1", [("nat", "r1")], usage_total=usage_total)]
    return _build(env, monkeypatch, NATIVE_CFG, recs).delegations[0]["tokens"]


@pytest.mark.parametrize("bad", BAD_VALUES, ids=BAD_IDS)
@pytest.mark.parametrize("key", ["input", "output", "cache_read", "cache_write"])
def test_report_delegation_tokens_with_a_bad_part_are_unknown(env, monkeypatch, bad, key):
    usage = {"input": 10, "output": 5, "cache_read": 2, "cache_write": 1, key: bad}
    assert _tokens_of(env, monkeypatch, usage) is None


@pytest.mark.parametrize(
    ("usage", "want"),
    [
        ({"input": 10, "output": 5, "cache_read": 2, "cache_write": 1}, 18),
        ({"input": 10}, 10),
        ({"input": 10, "output": None}, 10),
        ({"output": 5, "cache_read": 0}, 5),
        ({"input": "7", "output": 3}, 10),
    ],
    ids=repr,
)
def test_report_delegation_tokens_absent_or_none_parts_count_zero(env, monkeypatch, usage, want):
    assert _tokens_of(env, monkeypatch, usage) == want


@pytest.mark.parametrize("bad", BAD_VALUES, ids=BAD_IDS)
def test_report_run_row_bad_token_is_flagged_invalid(env, monkeypatch, bad):
    rows, *_ = _rows(env, monkeypatch, NATIVE_CFG, [run_rec("r1", "nat", usage={"input": bad})])
    assert rows[0]["usage_invalid"] is True


@pytest.mark.parametrize("usage", [{}, {"input": None}, {"input": 5, "output": 0}])
def test_report_run_row_absent_token_is_not_invalid(env, monkeypatch, usage):
    rows, *_ = _rows(env, monkeypatch, NATIVE_CFG, [run_rec("r1", "nat", usage=usage)])
    assert rows[0]["usage_invalid"] is False


# ---- tokens and credits: bench cell fields ----------------------------------------


def _rec(**kw):
    base = {"kind": "delegation", "rounds": [], "reviews": [],
            "cost_total": {"provider_usd": 0.1, "counterfactual_usd": 0.2}}
    base.update(kw)
    return base


@pytest.mark.parametrize("bad", BAD_VALUES, ids=BAD_IDS)
@pytest.mark.parametrize(
    ("key", "field", "other"),
    [("input", "worker_tokens_in", "worker_tokens_out"),
     ("output", "worker_tokens_out", "worker_tokens_in")],
)
def test_bench_bad_token_makes_that_field_none(bad, key, field, other):
    good = {"input": 100, "output": 50, "cache_read": 5, "cache_write": 5}
    out = bench_run.delegation_fields([_rec(usage_total=good), _rec(usage_total={**good, key: bad})])
    assert out[field] is None
    assert out[other] is not None


@pytest.mark.parametrize("bad", BAD_VALUES, ids=BAD_IDS)
@pytest.mark.parametrize("key", ["cache_read", "cache_write"])
def test_bench_bad_cache_token_makes_cache_none(bad, key):
    good = {"input": 100, "output": 50, "cache_read": 5, "cache_write": 5}
    out = bench_run.delegation_fields([_rec(usage_total=good), _rec(usage_total={**good, key: bad})])
    assert out["worker_tokens_cache"] is None
    assert out["worker_tokens_in"] == 200


def test_bench_one_bad_record_makes_the_sum_of_records_none():
    good = _rec(usage_total={"input": 100})
    bad = _rec(usage_total={"input": NAN})
    assert bench_run.delegation_fields([good, bad])["worker_tokens_in"] is None
    assert bench_run.delegation_fields([bad, good])["worker_tokens_in"] is None


def test_bench_absent_keys_still_count_zero():
    out = bench_run.delegation_fields([
        _rec(usage_total={"input": 100, "cache_read": 5}),
        _rec(usage_total={"input": 20, "output": None, "cache_write": 1}),
        _rec(),
    ])
    assert out["worker_tokens_in"] == 120
    assert out["worker_tokens_cache"] == 6
    assert out["worker_tokens_out"] is None  # 0 tokens: shown as None, as before


@pytest.mark.parametrize("bad", BAD_VALUES, ids=BAD_IDS)
def test_bench_bad_credits_total_makes_worker_credits_none(bad):
    out = bench_run.delegation_fields([_rec(credits_total=1.5), _rec(credits_total=bad)])
    assert out["worker_credits"] is None


def test_bench_credits_absent_or_none_count_zero_and_good_credits_sum():
    out = bench_run.delegation_fields([_rec(credits_total=1.5), _rec(credits_total=None), _rec()])
    assert out["worker_credits"] == pytest.approx(1.5)
    assert bench_run.delegation_fields([_rec(credits_total=1.5), _rec(credits_total="2")])[
        "worker_credits"] == pytest.approx(3.5)


def test_bench_num_returns_the_first_accepted_name():
    num = bench_run._num
    assert num({"a": NAN, "b": 2}, "a", "b") == 2
    assert num({"a": True, "b": -1, "c": "x"}, "a", "b", "c") is None
    assert num({"a": 3}, "a", "b") == 3
    assert num({}, "a") is None
    assert num(None, "a") is None
    assert num({"a": 0}, "a") == 0
    assert num({"a": INF}, "a") is None


# ---- overflowing sums --------------------------------------------------------------


def test_bench_two_costs_of_1e308_sum_to_unknown():
    recs = [_rec(cost_total={"provider_usd": 1e308, "counterfactual_usd": 1e308}) for _ in range(2)]
    out = bench_run.delegation_fields(recs)
    assert out["counterfactual_usd"] is None
    assert out["worker_usd"] is None


def test_bench_overflow_in_only_one_field_leaves_the_other():
    recs = [_rec(cost_total={"provider_usd": 1e308, "counterfactual_usd": 0.25}) for _ in range(2)]
    out = bench_run.delegation_fields(recs)
    assert out["worker_usd"] is None
    assert out["counterfactual_usd"] == pytest.approx(0.5)


def test_guard_bench_large_finite_costs_still_sum_and_zero_stays_zero():
    recs = [_rec(cost_total={"provider_usd": 1e300, "counterfactual_usd": 1e300}) for _ in range(2)]
    out = bench_run.delegation_fields(recs)
    assert out["counterfactual_usd"] == pytest.approx(2e300)
    zero = bench_run.delegation_fields([_rec(cost_total={"provider_usd": 0.0,
                                                         "counterfactual_usd": 0.0})])
    assert zero["worker_usd"] == 0.0
    assert zero["counterfactual_usd"] == 0.0


def test_report_two_costs_of_1e308_sum_to_unknown_in_provider_and_lane_rows(env, monkeypatch):
    c = {"provider_usd": 1e308, "counterfactual_usd": 1e308}
    recs = [run_rec("r1", "nat", cost=dict(c)), run_rec("r2", "nat", cost=dict(c))]
    rep = _build(env, monkeypatch, NATIVE_CFG, recs)
    p, lane = rep.providers[0], rep.lanes[0]
    assert p["provider_usd"] is None
    assert p["counterfactual_usd"] is None
    assert lane["provider_usd"] is None
    assert lane["counterfactual_usd"] is None


def test_report_overflowing_delegation_total_is_unknown(env, monkeypatch):
    recs = [
        deleg_rec("d1", [("nat", "r1"), ("nat", "r2")]),
        run_rec("r1", "nat", did="d1", cost={"provider_usd": 1e308}),
        run_rec("r2", "nat", did="d1", cost={"provider_usd": 1e308}),
    ]
    assert _build(env, monkeypatch, NATIVE_CFG, recs).delegations[0]["provider_usd"] is None


def test_report_overflowing_parent_usd_is_not_shown_as_a_total():
    rows = [
        {"lane": "g", "state": "done", "input": 1, "output": 1, "cache_read": 0, "cache_write": 0,
         "verification_passed": True, "counterfactual_usd": 0.1, "provider_usd": 0.1,
         "net_saving_usd": 0.0, "net_saving_usd_excl_provider": 0.1, "parent_calls": 0,
         "parent_usd": 1e308}
        for _ in range(2)
    ]
    out = cost.lane_rows(rows)[0]["parent_usd"]
    assert out is None or math.isfinite(out)


def test_guard_report_lane_sums_stay_when_known(env, monkeypatch):
    recs = [run_rec("r1", "nat", cost={"provider_usd": 0.0, "counterfactual_usd": 0.5}),
            run_rec("r2", "nat", cost={"provider_usd": 0.25, "counterfactual_usd": 0.5})]
    rep = _build(env, monkeypatch, NATIVE_CFG, recs)
    assert rep.providers[0]["provider_usd"] == pytest.approx(0.25)
    assert rep.lanes[0]["counterfactual_usd"] == pytest.approx(1.0)


def test_report_sum_or_none_and_loop_cost_sum_agree_on_overflow():
    from subagent.loop.loop import _cost_sum
    assert report._sum_or_none([1e308, 1e308]) is None
    assert _cost_sum([{"provider_usd": 1e308, "counterfactual_usd": 1.0}] * 2)["provider_usd"] is None
    assert report._sum_or_none([]) in (0.0, None)
    assert report._sum_or_none([0.0, 0.0]) == 0.0
    assert report._sum_or_none([None, 1.0]) is None
    assert report._sum_or_none([NAN, 1.0]) is None


def test_guard_cost_sum_empty_list_stays_none():
    from subagent.loop.loop import _cost_sum
    assert _cost_sum([]) == {"provider_usd": None, "counterfactual_usd": None}


# ---- package pricing table --------------------------------------------------------

GOOD_MODELS = {"claude-opus-5": {"input": 5.0, "output": 25.0}}
BAD_RATES = [NAN, INF, -INF, -1, True, "abc", "null", "nan"]
BAD_RATE_IDS = ["nan", "inf", "neg-inf", "neg1", "true", "garbage", "null", "nan-string"]


def _unpriced(p: cost.Pricing, model: str) -> bool:
    """True when `model` is unpriced: it does not resolve, or its aggregate price is None."""
    resolved = p.resolve(model)
    if resolved is None:
        return True
    return p.usd_aggregate(resolved, 1000, 1000, 0, 0, 0) is None


def _table(bad_model: dict) -> dict:
    return {"models": {**GOOD_MODELS, "bad": bad_model}}


@pytest.mark.parametrize("bad", BAD_RATES, ids=BAD_RATE_IDS)
@pytest.mark.parametrize("which", ["input", "output", "cache_read_multiplier"])
def test_pricing_model_with_a_rejected_rate_is_unpriced(bad, which):
    spec = {"input": 1.0, "output": 2.0, which: bad}
    p = cost.Pricing(_table(spec))
    assert _unpriced(p, "bad")
    # a good model next to it is unaffected
    good = p.usd_aggregate("claude-opus-5", 1000, 1000, 0, 0, 0)
    assert good == pytest.approx((1000 * 5.0 + 1000 * 25.0) / M)


@pytest.mark.parametrize("bad", BAD_RATES, ids=BAD_RATE_IDS)
@pytest.mark.parametrize("which", ["long_prompt_threshold", "long_input", "long_output"])
def test_pricing_tiered_model_with_a_rejected_tier_value_is_unpriced(bad, which):
    spec = {"input": 0.1, "output": 0.5, "long_prompt_threshold": 100_000,
            "long_input": 0.5, "long_output": 2.5, which: bad}
    p = cost.Pricing(_table(spec))
    # below and above the threshold: never priced at 0, at the short rates or at another tier
    assert _unpriced(p, "bad")
    resolved = p.resolve("bad")
    if resolved is not None:
        assert p.usd_aggregate(resolved, 200_000, 10, 0, 0, 0) is None
        assert p.usd_aggregate(resolved, 0, 0, 0, 0, 0) is None


def test_pricing_loaded_from_a_toml_table_with_a_bad_rate_is_unpriced(tmp_path):
    path = tmp_path / "pricing.toml"
    path.write_text(
        'counterfactual_model = "claude-opus-5"\n'
        "[models.claude-opus-5]\ninput = 5.0\noutput = 25.0\n"
        "[models.nan-model]\ninput = nan\noutput = 1.0\n"
        "[models.neg-model]\ninput = -2.0\noutput = 1.0\n"
        '[models.null-model]\ninput = "null"\noutput = 1.0\n'
        "[models.true-model]\ninput = true\noutput = 1.0\n",
        encoding="utf-8",
    )
    p = cost.load_pricing(path, None)
    for name in ("nan-model", "neg-model", "null-model", "true-model"):
        assert _unpriced(p, name), name
    assert p.usd_aggregate("claude-opus-5", 1000, 0, 0, 0, 0) == pytest.approx(1000 * 5.0 / M)


def test_guard_packaged_pricing_still_prices_every_listed_model():
    p = cost.load_pricing(cost.DEFAULT_PRICING, None)
    assert p.models
    for name in p.models:
        resolved = p.resolve(name)
        assert resolved == name
        usd = p.usd_aggregate(name, 1000, 1000, 0, 0, 0)
        assert usd is not None and usd > 0


def test_guard_tiered_pricing_rules_are_unchanged():
    p = cost.Pricing({"models": {
        "claude-opus-5": {"input": 5.0, "output": 25.0},
        "tier": {"input": 0.1, "output": 0.5, "long_prompt_threshold": 100_000,
                 "long_input": 0.5, "long_output": 2.5},
    }})
    assert p.usd_aggregate("tier", 100_000, 0, 0, 0, 0) == pytest.approx(100_000 * 0.1 / M)
    assert p.usd_aggregate("tier", 100_001, 0, 0, 0, 0) is None
    assert p.usd_message("tier", 100_001, 1000, 0, 0, 0) == pytest.approx(
        (100_001 * 0.5 + 1000 * 2.5) / M)
    assert p.usd_message("tier", 1000, 1000, 0, 0, 0) == pytest.approx(
        (1000 * 0.1 + 1000 * 0.5) / M)


def test_guard_untiered_cache_multiplier_and_numeric_string_rates():
    p = cost.Pricing({"models": {
        "claude-opus-5": {"input": "5.0", "output": 25, "cache_read_multiplier": 0.5},
    }})
    assert p.usd_aggregate("claude-opus-5", 0, 0, 1000, 0, 0) == pytest.approx(1000 * 5.0 * 0.5 / M)
    assert p.usd_aggregate("claude-opus-5", 0, 1000, 0, 0, 0) == pytest.approx(1000 * 25 / M)


def test_guard_a_real_zero_rate_is_a_free_model_not_unpriced():
    p = cost.Pricing({"models": {
        "claude-opus-5": {"input": 5.0, "output": 25.0},
        "free": {"input": 0.0, "output": 0.0},
    }})
    assert p.usd_aggregate("free", 1000, 1000, 0, 0, 0) == 0.0


def test_report_counterfactual_for_a_rejected_rate_model_is_unknown(env, monkeypatch):
    models = (
        "[pricing.models.good]\ninput = 1.0\noutput = 2.0\n"
        "[pricing.models.bad]\ninput = nan\noutput = 2.0\n"
    )
    usage = {"input": 1000, "output": 1000}
    recs = [run_rec("r1", "nat", usage=usage, cost={"counterfactual_usd": 0.5}, model="bad"),
            run_rec("r2", "nat", usage=usage, cost={"counterfactual_usd": 0.5}, model="good")]
    # The counterfactual model is the configured one, whatever the run's own model.
    bad_text = provider_block("nat") + '[pricing]\ncounterfactual = "bad"\n' + models
    rows, *_ = _rows(env, monkeypatch, bad_text, recs)
    by = {r["run_id"]: r for r in rows}
    assert by["r1"]["counterfactual_usd"] is None
    assert by["r2"]["counterfactual_usd"] is None
    good_text = provider_block("nat") + '[pricing]\ncounterfactual = "good"\n' + models
    rows, *_ = _rows(env, monkeypatch, good_text, recs)
    by = {r["run_id"]: r for r in rows}
    want = (1000 * 1.0 + 1000 * 2.0) / M
    assert by["r1"]["counterfactual_usd"] == pytest.approx(want)
    assert by["r2"]["counterfactual_usd"] == pytest.approx(want)
