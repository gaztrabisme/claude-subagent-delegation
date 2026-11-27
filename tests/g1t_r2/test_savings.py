"""G1t round 2 section 1 (B1): a saving is a signed difference and may be negative.

Reference values are what 49ee8c9 (before G1t) computed for valid inputs. All numbers are
chosen binary-exact so equality is exact.
"""

from __future__ import annotations

import pytest

from subagent import config, report
from subagent.telemetry import cost

from ..g1t.helpers import isolate_config, provider_block, run_rec, write_config, write_trace

M = 1_000_000


def _pricing() -> cost.Pricing:
    # counterfactual "cf" is $1/M in and out; the parent's model "pm" is $4/M;
    # lane "p" is a local lane whose every run costs $0.5.
    return cost.Pricing(
        {
            "models": {
                "cf": {"input": 1.0, "output": 1.0},
                "pm": {"input": 4.0, "output": 4.0},
            },
            "provider": {"p": {"kind": "local", "usd": 0.5}},
            "counterfactual_model": "cf",
        }
    )


def _join_run(idx: int, inp: int, lane: str = "p") -> dict:
    return {
        "idx": idx, "lane": lane, "model": "m", "run_id": f"r{idx}", "agent_id": "a",
        "session_id": "s", "source": "t", "ts": 1789700100.0 + idx, "state": "completed",
        "finish_reason": "completed", "elapsed_seconds": 1.0, "verification_passed": True,
        "error": None, "input": inp, "output": 0, "cache_read": 0, "cache_write": 0,
        "duplicate_run_id": False,
    }


def _parent_msg(input_tokens: int) -> dict:
    return {"model": "pm", "usage": {"input_tokens": input_tokens}}


def _linked_rows(parent_tokens: int | None, run_tokens: int = M) -> list[dict]:
    """One run (cf = run_tokens/M dollars) whose parent turn is parent_tokens of 'pm'."""
    run = _join_run(0, run_tokens)
    if parent_tokens is None:
        return cost.build_rows(_pricing(), [run], {}, {}, {})
    calls = {"t": {"msg_id": "m", "ts": 1.0, "session_id": "s", "project": "proj"}}
    return cost.build_rows(_pricing(), [run], calls, {"m": _parent_msg(parent_tokens)}, {0: ["t"]})


# ---- telemetry.cost: one run ------------------------------------------------------


def test_parent_above_counterfactual_gives_the_exact_negative_saving():
    # counterfactual 1.0, parent 4.0, provider 0.5 -> excl -3.0, net -3.5
    (row,) = _linked_rows(parent_tokens=M)
    assert row["counterfactual_usd"] == 1.0
    assert row["parent_usd"] == 4.0
    assert row["provider_usd"] == 0.5
    assert row["net_saving_usd_excl_provider"] == -3.0
    assert row["net_saving_usd"] == -3.5


def test_negative_saving_is_not_unknown_and_not_clamped_to_zero():
    (row,) = _linked_rows(parent_tokens=2 * M)
    assert row["net_saving_usd_excl_provider"] == -7.0
    assert row["net_saving_usd"] == -7.5
    assert row["net_saving_usd"] is not None
    assert row["net_saving_usd"] != 0.0


def test_guard_provider_alone_pushes_the_net_saving_negative():
    # parent 0.25, counterfactual 1.0: excl +0.75, provider 0.5 -> net +0.25; then a bigger run
    (row,) = _linked_rows(parent_tokens=M // 16)
    assert row["net_saving_usd_excl_provider"] == 0.75
    assert row["net_saving_usd"] == 0.25
    (small,) = _linked_rows(parent_tokens=None, run_tokens=M // 4)  # cf 0.25, parent 0, prov 0.5
    assert small["net_saving_usd_excl_provider"] == 0.25
    assert small["net_saving_usd"] == -0.25


def test_guard_positive_and_zero_savings_are_unchanged():
    (row,) = _linked_rows(parent_tokens=M // 4)  # parent 1.0 = counterfactual
    assert row["net_saving_usd_excl_provider"] == 0.0
    assert row["net_saving_usd"] == -0.5
    (none,) = _linked_rows(parent_tokens=None)  # no parent: excl = cf = 1.0
    assert none["net_saving_usd_excl_provider"] == 1.0
    assert none["net_saving_usd"] == 0.5


def test_unknown_provider_cost_leaves_the_net_saving_unknown_but_not_the_negative_excl_one():
    pricing = _pricing()
    pricing.providers = {}  # the lane has no cost spec: provider_usd is unknown
    run = _join_run(0, M)
    calls = {"t": {"msg_id": "m", "ts": 1.0, "session_id": "s", "project": "proj"}}
    (row,) = cost.build_rows(pricing, [run], calls, {"m": _parent_msg(M)}, {0: ["t"]})
    assert row["provider_usd"] is None
    assert row["net_saving_usd"] is None
    assert row["net_saving_usd_excl_provider"] == -3.0


# ---- telemetry.cost: lane sums ----------------------------------------------------


def _lane_of(parent_tokens_by_run: list[int | None]) -> dict:
    pricing = _pricing()
    runs = [_join_run(i, M) for i in range(len(parent_tokens_by_run))]
    calls, messages, linked = {}, {}, {}
    for i, tokens in enumerate(parent_tokens_by_run):
        if tokens is None:
            continue
        calls[f"t{i}"] = {"msg_id": f"m{i}", "ts": 1.0, "session_id": "s", "project": "proj"}
        messages[f"m{i}"] = _parent_msg(tokens)
        linked[i] = [f"t{i}"]
    rows = cost.build_rows(pricing, runs, calls, messages, linked)
    (lane,) = cost.lane_rows(rows)
    return lane


def test_lane_with_mixed_signs_sums_them():
    # run 0: parent 4.0 -> excl -3.0, net -3.5. run 1: no parent -> excl +1.0, net +0.5.
    lane = _lane_of([M, None])
    assert lane["net_saving_usd_excl_provider"] == -2.0
    assert lane["net_saving_usd"] == -3.0


def test_lane_of_all_negative_savings_shows_the_negative_total():
    lane = _lane_of([M, M])
    assert lane["net_saving_usd_excl_provider"] == -6.0
    assert lane["net_saving_usd"] == -7.0


def test_lane_where_negative_and_positive_cancel_shows_zero_not_unknown():
    # excl: -3.0 + 1.0 + 1.0 + 1.0 = 0.0; net: -3.5 + 0.5 + 0.5 + 0.5 = -2.0
    lane = _lane_of([M, None, None, None])
    assert lane["net_saving_usd_excl_provider"] == 0.0
    assert lane["net_saving_usd"] == -2.0


def test_guard_lane_of_positive_savings_still_sums_and_other_sums_are_unchanged():
    lane = _lane_of([None, None])
    assert lane["net_saving_usd_excl_provider"] == 2.0
    assert lane["net_saving_usd"] == 1.0
    assert lane["counterfactual_usd"] == 2.0
    assert lane["provider_usd"] == 1.0
    assert lane["parent_usd"] == 0.0


def test_lane_negative_total_with_one_unknown_part_is_unknown():
    rows = [
        {"lane": "g", "state": "done", "input": 1, "output": 1, "cache_read": 0, "cache_write": 0,
         "verification_passed": True, "counterfactual_usd": 1.0, "provider_usd": 0.5,
         "net_saving_usd": -3.5, "net_saving_usd_excl_provider": -3.0, "parent_calls": 1,
         "parent_usd": 4.0},
        {"lane": "g", "state": "done", "input": 1, "output": 1, "cache_read": 0, "cache_write": 0,
         "verification_passed": True, "counterfactual_usd": 1.0, "provider_usd": None,
         "net_saving_usd": None, "net_saving_usd_excl_provider": 1.0, "parent_calls": 0,
         "parent_usd": 0.0},
    ]
    (lane,) = cost.lane_rows(rows)
    assert lane["net_saving_usd"] is None
    assert lane["net_saving_usd_excl_provider"] == -2.0  # every part known


def test_guard_lane_negative_saving_that_would_overflow_is_unknown_and_never_raises():
    base = {"lane": "g", "state": "done", "input": 1, "output": 1, "cache_read": 0,
            "cache_write": 0, "verification_passed": True, "counterfactual_usd": 1.0,
            "provider_usd": 0.5, "parent_calls": 0, "parent_usd": 0.0}
    rows = [dict(base, net_saving_usd=-1e308, net_saving_usd_excl_provider=-1e308)] * 2
    (lane,) = cost.lane_rows(rows)
    assert lane["net_saving_usd"] is None
    assert lane["net_saving_usd_excl_provider"] is None


# ---- subagent report path ---------------------------------------------------------

CFG = provider_block("nat")


@pytest.fixture
def env(tmp_path, monkeypatch):
    isolate_config(monkeypatch, tmp_path)
    path = write_config(tmp_path, CFG)
    monkeypatch.setenv("SUBAGENT_CONFIG", str(path))
    return tmp_path


def _build(tmp_path, records):
    return report.build([write_trace(tmp_path, records)], None, None)


def _priced(run_id: str, cf: float, prov: float) -> dict:
    return run_rec(run_id, "nat", cost={"counterfactual_usd": cf, "provider_usd": prov})


def test_report_run_whose_provider_cost_exceeds_the_counterfactual_is_negative(env):
    rep = _build(env, [_priced("r1", 0.25, 0.75)])
    (lane,) = rep.lanes
    assert lane["net_saving_usd"] == -0.5
    assert lane["net_saving_usd_excl_provider"] == 0.25  # no parent turns in the report path
    (prov,) = rep.providers
    assert prov["saving_usd"] == -0.5


def test_report_lane_with_mixed_signs_shows_the_signed_total(env):
    # r1: +0.75, r2: -0.5 -> lane net 0.25; excl-provider is the counterfactual sum 1.25
    rep = _build(env, [_priced("r1", 1.0, 0.25), _priced("r2", 0.25, 0.75)])
    (lane,) = rep.lanes
    assert lane["net_saving_usd"] == 0.25
    assert lane["net_saving_usd_excl_provider"] == 1.25
    assert lane["counterfactual_usd"] == 1.25
    assert lane["provider_usd"] == 1.0
    (prov,) = rep.providers
    assert prov["saving_usd"] == 0.25


def test_report_lane_of_two_negative_runs_shows_the_negative_total(env):
    rep = _build(env, [_priced("r1", 0.25, 0.5), _priced("r2", 0.25, 1.0)])
    (lane,) = rep.lanes
    assert lane["net_saving_usd"] == -1.0
    assert rep.providers[0]["saving_usd"] == -1.0


def test_guard_report_run_rows_carry_the_negative_saving(env):
    settings = config.load()
    rows, *_ = report._priced_run_rows(settings, [_priced("r1", 0.25, 0.75)])
    assert rows[0]["net_saving_usd"] == -0.5


def test_guard_report_positive_lane_saving_is_unchanged(env):
    rep = _build(env, [_priced("r1", 1.0, 0.25), _priced("r2", 0.5, 0.25)])
    (lane,) = rep.lanes
    assert lane["net_saving_usd"] == 1.0
    assert rep.providers[0]["saving_usd"] == 1.0


def test_guard_report_unknown_part_leaves_the_lane_saving_unknown(env):
    rep = _build(env, [_priced("r1", 0.25, 0.75), run_rec("r2", "nat")])
    (lane,) = rep.lanes
    assert lane["net_saving_usd"] is None
    assert lane["net_saving_usd_excl_provider"] is None
