"""G1r round 2: a block with no cost at all is unknown, never $0 (SPEC.md).

Tests marked GUARD pass on the current code and must keep passing.
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import pytest

from subagent.loop import loop as delegate

ROOT = Path(__file__).resolve().parents[2]


def _load(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


bench_run = _load("g1r_r2_bench_run", ROOT / "bench" / "run.py")

PRICED = {"provider_usd": 0.1, "counterfactual_usd": 0.5}


@pytest.mark.parametrize(
    "costs",
    [
        [None],
        [None, PRICED],
        [PRICED, None],
        ["x"],
        [PRICED, "x"],
        [],
    ],
    ids=["none", "none-then-priced", "priced-then-none", "string", "priced-then-string", "empty"],
)
def test_cost_sum_non_dict_or_empty_is_unknown(costs: list) -> None:
    out = delegate._cost_sum(costs)
    assert out["counterfactual_usd"] is None
    assert out["provider_usd"] is None


def test_cost_sum_all_present_sums_guard() -> None:
    out = delegate._cost_sum([
        {"provider_usd": 0.1, "counterfactual_usd": 0.5},
        {"provider_usd": 0.2, "counterfactual_usd": 0.25},
    ])
    assert out["counterfactual_usd"] == pytest.approx(0.75)
    assert out["provider_usd"] == pytest.approx(0.3)


def test_cost_sum_real_zero_stays_zero_guard() -> None:
    out = delegate._cost_sum([{"provider_usd": 0.0, "counterfactual_usd": 0.0}])
    assert out["counterfactual_usd"] == 0.0
    assert out["provider_usd"] == 0.0


def test_cost_sum_dict_with_missing_value_still_unknown_guard() -> None:
    out = delegate._cost_sum([{"provider_usd": 0.0}])
    assert out["counterfactual_usd"] is None


def test_record_from_unknown_block_is_none_in_bench_cell() -> None:
    cost_total = delegate._cost_sum([None])
    record = {"cost_total": cost_total, "rounds": [], "reviews": []}
    assert cost_total["counterfactual_usd"] is None
    fields = bench_run.delegation_fields([record])
    assert fields["counterfactual_usd"] is None
    assert fields["worker_usd"] is None
