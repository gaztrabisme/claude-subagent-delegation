"""G1r acceptance: an unpriced run makes a counterfactual sum unpriced, never $0 (SPEC.md).

Tests marked GUARD pass on the current code and must keep passing.
"""

from __future__ import annotations

import csv
import importlib.util
import io
import sys
from pathlib import Path

import pytest

from subagent.loop import loop as delegate
from subagent.telemetry import cost

ROOT = Path(__file__).resolve().parents[2]


def _load(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


bench_run = _load("g1r_bench_run", ROOT / "bench" / "run.py")


# (a) loop._cost_sum ------------------------------------------------------------------


@pytest.mark.parametrize(
    "costs",
    [
        [{"provider_usd": 0.0, "counterfactual_usd": 0.5}, {"provider_usd": 0.0}],
        [{"provider_usd": 0.0, "counterfactual_usd": 0.5},
         {"provider_usd": 0.0, "counterfactual_usd": None}],
        [{"provider_usd": 0.0, "counterfactual_usd": None},
         {"provider_usd": 0.0, "counterfactual_usd": 0.5}],
        [{"provider_usd": 0.0, "counterfactual_usd": None}],
        [{"provider_usd": 0.0}],
    ],
)
def test_cost_sum_unpriced_counterfactual_is_none(costs: list[dict]) -> None:
    assert delegate._cost_sum(costs)["counterfactual_usd"] is None


def test_cost_sum_all_present_sums_guard() -> None:
    out = delegate._cost_sum([
        {"provider_usd": 0.1, "counterfactual_usd": 0.5},
        {"provider_usd": 0.2, "counterfactual_usd": 0.25},
    ])
    assert out["counterfactual_usd"] == pytest.approx(0.75)
    assert out["provider_usd"] == pytest.approx(0.3)


def test_cost_sum_present_zero_counterfactual_stays_zero_guard() -> None:
    out = delegate._cost_sum([{"provider_usd": 0.0, "counterfactual_usd": 0.0}])
    assert out["counterfactual_usd"] == 0.0


def test_cost_sum_provider_rule_unchanged_guard() -> None:
    both = [{"provider_usd": 0.1, "counterfactual_usd": 1.0},
            {"provider_usd": None, "counterfactual_usd": 1.0}]
    assert delegate._cost_sum(both)["provider_usd"] is None
    assert delegate._cost_sum(both)["counterfactual_usd"] == pytest.approx(2.0)
    assert delegate._cost_sum([])["provider_usd"] is None


# (b) bench/run.py cell sums -----------------------------------------------------------


def _rec(cf=0.5, prov=0.1, key_cf=True) -> dict:
    cost_total: dict = {"provider_usd": prov}
    if key_cf:
        cost_total["counterfactual_usd"] = cf
    return {"cost_total": cost_total, "rounds": [], "reviews": []}


@pytest.mark.parametrize(
    "records",
    [
        [_rec(0.5), _rec(key_cf=False)],
        [_rec(0.5), _rec(None)],
        [_rec(None), _rec(0.5)],
        [_rec(None)],
        [_rec(0.5), {"rounds": [], "reviews": []}],
    ],
)
def test_bench_cell_counterfactual_none_when_any_unpriced(records: list[dict]) -> None:
    assert bench_run.delegation_fields(records)["counterfactual_usd"] is None


def test_bench_csv_cell_empty_or_unpriced_never_zero(tmp_path: Path) -> None:
    fields = bench_run.delegation_fields([_rec(0.5), _rec(None)])
    out = tmp_path / "results.csv"
    bench_run.write_csv(out, [{"cell": "c1", **fields}])
    (row,) = csv.DictReader(out.open(newline=""))
    assert row["counterfactual_usd"] in ("", "unpriced"), row["counterfactual_usd"]


def test_bench_cell_counterfactual_all_present_sums_guard() -> None:
    fields = bench_run.delegation_fields([_rec(0.5), _rec(0.25)])
    assert fields["counterfactual_usd"] == pytest.approx(0.75)


def test_bench_cell_empty_records_all_null_guard() -> None:
    assert bench_run.delegation_fields([])["counterfactual_usd"] is None


def test_bench_fallback_provider_usd_none_when_any_record_unpriced() -> None:
    fields = bench_run.delegation_fields([_rec(prov=0.2), _rec(prov=None)])
    assert fields["worker_usd"] is None


def test_bench_fallback_provider_usd_missing_key_is_unpriced() -> None:
    bare = {"cost_total": {"counterfactual_usd": 0.5}, "rounds": [], "reviews": []}
    fields = bench_run.delegation_fields([_rec(prov=0.2), bare])
    assert fields["worker_usd"] is None


def test_bench_fallback_provider_usd_sums_when_all_present_guard() -> None:
    fields = bench_run.delegation_fields([_rec(prov=0.2), _rec(prov=0.3)])
    assert fields["worker_usd"] == pytest.approx(0.5)


def test_bench_fallback_real_zero_total_stays_zero() -> None:
    fields = bench_run.delegation_fields([_rec(prov=0.0), _rec(prov=0.0)])
    assert fields["worker_usd"] == 0.0 and fields["worker_usd"] is not None


# (c) cost._fmt ------------------------------------------------------------------------


@pytest.mark.parametrize("kind", ["usd", "usd_unpriced"])
def test_fmt_exact_zero_prints_0_00(kind: str) -> None:
    assert cost._fmt(0.0, kind) == "0.00"
    assert cost._fmt(0, kind) == "0.00"


def test_fmt_nonzero_and_none_unchanged_guard() -> None:
    assert cost._fmt(1234.5, "usd") == "1,234.50"
    assert cost._fmt(None, "usd") == "null"
    assert cost._fmt(None, "usd_unpriced") == "unpriced"


def test_print_table_zero_parent_usd_reads_0_00() -> None:
    lane = {"lane": "omlx", "runs": 1, "verified_passed": 1, "verified_rate": 1.0,
            "refusals": 0, "child_tokens": 10, "counterfactual_usd": 0.0,
            "parent_usd": 0.0, "provider_usd": 0.0, "net_saving_usd": 0.0,
            "net_saving_usd_excl_provider": 0.0, "joined_fraction": 1.0}
    buf = io.StringIO()
    cost.print_table([lane], out=buf)
    assert "0.00" in buf.getvalue().splitlines()[-1].split()
