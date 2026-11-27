"""G1s round-2 acceptance (SPEC.md): overflow and non-finite costs are unknown."""

from __future__ import annotations

import importlib.util
import math
import sys
from pathlib import Path

import pytest

from subagent import report
from subagent.loop.loop import _cost_sum

ROOT = Path(__file__).resolve().parents[2]


def _load(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


bench_run = _load("g1s_r2_bench_run", ROOT / "bench" / "run.py")

NAN = float("nan")
INF = float("inf")
NEG_INF = float("-inf")
FIELDS = ["provider_usd", "counterfactual_usd"]
OTHER = {"provider_usd": "counterfactual_usd", "counterfactual_usd": "provider_usd"}


# ---- item 1: _cost_sum overflow ---------------------------------------------

HUGE_INT = 10**400


@pytest.mark.parametrize("field", FIELDS)
def test_huge_int_makes_field_none_and_never_raises(field):
    out = _cost_sum([{field: HUGE_INT, OTHER[field]: 1.0}])
    assert out[field] is None
    assert out[OTHER[field]] is not None
    assert out[OTHER[field]] == pytest.approx(1.0)


@pytest.mark.parametrize("field", FIELDS)
def test_huge_int_in_one_of_several_entries(field):
    good = {"provider_usd": 0.5, "counterfactual_usd": 0.25}
    bad = dict(good)
    bad[field] = -HUGE_INT
    out = _cost_sum([good, bad])
    assert out[field] is None
    assert out[OTHER[field]] is not None


@pytest.mark.parametrize("field", FIELDS)
def test_overflowing_sum_is_none(field):
    entries = [{"provider_usd": 1.0, "counterfactual_usd": 1.0} for _ in range(2)]
    for e in entries:
        e[field] = 1e308
    out = _cost_sum(entries)
    assert out[field] is None
    assert out[OTHER[field]] is not None
    assert math.isfinite(out[OTHER[field]])
    assert out[OTHER[field]] == pytest.approx(2.0)


def test_overflowing_sum_in_both_fields():
    out = _cost_sum([{"provider_usd": 1e308, "counterfactual_usd": 1e308}] * 2)
    assert out["provider_usd"] is None
    assert out["counterfactual_usd"] is None


def test_guard_large_but_finite_sum_stays():
    out = _cost_sum([{"provider_usd": 1e300, "counterfactual_usd": 1e300}] * 2)
    assert out["provider_usd"] is not None and math.isfinite(out["provider_usd"])
    assert out["provider_usd"] == pytest.approx(2e300)


@pytest.mark.parametrize("field", FIELDS)
@pytest.mark.parametrize("bad", [NAN, INF, NEG_INF, True, False, "1.5", [], {}])
def test_guard_g1s_non_numbers_still_none(field, bad):
    out = _cost_sum([{field: bad, OTHER[field]: 1.0}])
    assert out[field] is None
    assert out[OTHER[field]] == pytest.approx(1.0)


def test_guard_g1r_rules_unchanged():
    assert _cost_sum([None]) == {"provider_usd": None, "counterfactual_usd": None}
    assert _cost_sum([]) == {"provider_usd": None, "counterfactual_usd": None}
    out = _cost_sum([{"provider_usd": 1.0}])
    assert out["provider_usd"] == pytest.approx(1.0)
    assert out["counterfactual_usd"] is None
    out = _cost_sum([{"provider_usd": 0.0, "counterfactual_usd": 0.0}])
    assert out["provider_usd"] == 0.0 and out["counterfactual_usd"] == 0.0
    out = _cost_sum([{"provider_usd": 1, "counterfactual_usd": 2},
                     {"provider_usd": 0.5, "counterfactual_usd": 3}])
    assert out["provider_usd"] == pytest.approx(1.5)
    assert out["counterfactual_usd"] == pytest.approx(5.0)


# ---- item 2: report._num ----------------------------------------------------


@pytest.mark.parametrize("v", [
    True, False, NAN, INF, NEG_INF,
    "nan", "NaN", "inf", "Infinity", "-inf", "-Infinity", " inf ",
    HUGE_INT, -HUGE_INT,
])
def test_report_num_unknown(v):
    assert report._num(v) is None


@pytest.mark.parametrize("v", [None, "null", "unknown", "", "  ", "abc", [], {}, object()])
def test_guard_report_num_unchanged_unknowns(v):
    assert report._num(v) is None


@pytest.mark.parametrize("v,expected", [
    ("1.5", 1.5), (" 2 ", 2.0), (3, 3.0), (0, 0.0), (0.0, 0.0), (2.5, 2.5),
])
def test_guard_report_num_finite(v, expected):
    out = report._num(v)
    assert out is not None
    assert isinstance(out, float)
    assert out == pytest.approx(expected)


@pytest.mark.parametrize("v", [-1.25, -0.5, -1])
def test_report_num_negative_is_unknown(v):
    assert report._num(v) is None


# ---- item 3: bench.run._num -------------------------------------------------


@pytest.mark.parametrize("bad", [NAN, INF, NEG_INF])
def test_bench_num_skips_non_finite_to_next_name(bad):
    assert bench_run._num({"a": bad, "b": 2}, "a", "b") == 2


@pytest.mark.parametrize("bad", [NAN, INF, NEG_INF])
def test_bench_num_non_finite_only_is_none(bad):
    assert bench_run._num({"a": bad}, "a") is None
    assert bench_run._num({"a": bad, "b": bad}, "a", "b") is None


def test_guard_bench_num_unchanged():
    assert bench_run._num({"a": 1.5}, "a") == 1.5
    assert bench_run._num({"a": 0}, "a") == 0
    assert bench_run._num({"a": True, "b": 3}, "a", "b") == 3
    assert bench_run._num({"a": "1", "b": 4}, "a", "b") == 4
    assert bench_run._num({"b": 4}, "a", "b") == 4
    assert bench_run._num({"a": None}, "a") is None
    assert bench_run._num(None, "a") is None
    assert bench_run._num([], "a") is None


# ---- item 4: end to end -----------------------------------------------------

BAD_TOTALS = [
    pytest.param(NAN, id="nan"),
    pytest.param(INF, id="inf"),
    pytest.param(NEG_INF, id="neg_inf"),
    pytest.param(True, id="true"),
    pytest.param(False, id="false"),
]


def _rec(did, cost_total, run_ids=("r1",)):
    return {
        "kind": "delegation", "delegation_id": did, "ts": 1789700600.0,
        "rounds": [{"provider": "glm", "run_id": r} for r in run_ids],
        "reviews": [], "cost_total": cost_total,
    }


@pytest.mark.parametrize("bad", BAD_TOTALS)
def test_price_delegations_bad_recorded_falls_back_to_runs(bad):
    d = _rec("d1", {"provider_usd": bad, "counterfactual_usd": bad})
    out = report.price_delegations([d], [{"run_id": "r1", "provider_usd": 0.75}])
    assert out["d1"] is not None
    assert out["d1"] == pytest.approx(0.75)


@pytest.mark.parametrize("bad", BAD_TOTALS)
def test_price_delegations_bad_recorded_no_priced_runs_is_none(bad):
    d = _rec("d1", {"provider_usd": bad})
    assert report.price_delegations([d], [])["d1"] is None
    assert report.price_delegations([d], [{"run_id": "r1", "provider_usd": None}])["d1"] is None


def test_guard_price_delegations_recorded_number_wins():
    d = _rec("d1", {"provider_usd": 2.0})
    out = report.price_delegations([d], [{"run_id": "r1", "provider_usd": 0.75}])
    assert out["d1"] == pytest.approx(2.0)
    d0 = _rec("d0", {"provider_usd": 0.0})
    assert report.price_delegations([d0], [])["d0"] == 0.0


@pytest.mark.parametrize("bad", BAD_TOTALS)
def test_delegation_fields_no_config_bad_totals_unknown(bad):
    rec = _rec("d1", {"provider_usd": bad, "counterfactual_usd": bad})
    fields = bench_run.delegation_fields([rec])
    assert fields["counterfactual_usd"] is None
    assert fields["worker_usd"] is None


@pytest.mark.parametrize("bad", BAD_TOTALS)
def test_delegation_fields_one_bad_among_good_is_unknown(bad):
    good = _rec("d1", {"provider_usd": 1.0, "counterfactual_usd": 2.0})
    broken = _rec("d2", {"provider_usd": bad, "counterfactual_usd": bad})
    fields = bench_run.delegation_fields([good, broken])
    assert fields["counterfactual_usd"] is None
    assert fields["worker_usd"] is None


def test_guard_delegation_fields_good_totals_sum():
    a = _rec("d1", {"provider_usd": 1.0, "counterfactual_usd": 2.0})
    b = _rec("d2", {"provider_usd": 0.5, "counterfactual_usd": 0.25})
    fields = bench_run.delegation_fields([a, b])
    assert fields["worker_usd"] == pytest.approx(1.5)
    assert fields["counterfactual_usd"] == pytest.approx(2.25)
