"""G1s acceptance (SPEC.md): non-number costs are unknown in `_cost_sum`; the
report.py config path never counts a `_cost_sum([None])` delegation as $0.

Item 1 tests fail on the code before G1s; item 2 tests are coverage and may pass already.
"""

from __future__ import annotations

import importlib.util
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


bench_run = _load("g1s_bench_run", ROOT / "bench" / "run.py")

NAN = float("nan")
INF = float("inf")
NEG_INF = float("-inf")

# (id, value) for every non-number the spec lists.
BAD = [
    ("str_number", "1.5"),
    ("str_word", "abc"),
    ("list", []),
    ("dict", {}),
    ("true", True),
    ("false", False),
    ("nan", NAN),
    ("inf", INF),
    ("neg_inf", NEG_INF),
]
BAD_PARAMS = [pytest.param(v, id=i) for i, v in BAD]
FIELDS = ["provider_usd", "counterfactual_usd"]
OTHER = {"provider_usd": "counterfactual_usd", "counterfactual_usd": "provider_usd"}


# ---- item 1 -----------------------------------------------------------------


@pytest.mark.parametrize("field", FIELDS)
@pytest.mark.parametrize("bad", BAD_PARAMS)
def test_non_number_makes_that_field_none_and_clean_field_still_sums(field, bad):
    entry = {field: bad, OTHER[field]: 1.0}
    out = _cost_sum([entry])
    assert out[field] is None
    assert out[OTHER[field]] is not None
    assert out[OTHER[field]] == pytest.approx(1.0)


@pytest.mark.parametrize("field", FIELDS)
@pytest.mark.parametrize("bad", BAD_PARAMS)
def test_non_number_in_one_of_several_entries_makes_sum_none(field, bad):
    good = {"provider_usd": 0.5, "counterfactual_usd": 0.25}
    other = {"provider_usd": 0.5, "counterfactual_usd": 0.25}
    other[field] = bad
    out = _cost_sum([good, other])
    assert out[field] is None
    clean = OTHER[field]
    assert out[clean] is not None
    assert out[clean] == pytest.approx(1.0 if clean == "provider_usd" else 0.5)


@pytest.mark.parametrize("bad", BAD_PARAMS)
def test_non_number_in_both_fields_makes_both_none(bad):
    out = _cost_sum([{"provider_usd": bad, "counterfactual_usd": bad}])
    assert out["provider_usd"] is None
    assert out["counterfactual_usd"] is None


def test_spec_example_clean_provider_summed_counterfactual_none():
    out = _cost_sum([{"provider_usd": 1.0, "counterfactual_usd": "x"}])
    assert out["provider_usd"] is not None
    assert out["provider_usd"] == pytest.approx(1.0)
    assert out["counterfactual_usd"] is None


# ---- G1r / G1r round-2 rules still hold (guards) ----------------------------


def test_guard_missing_or_none_is_unknown():
    out = _cost_sum([{"provider_usd": 1.0}])
    assert out["provider_usd"] == pytest.approx(1.0)
    assert out["counterfactual_usd"] is None
    out = _cost_sum([{"provider_usd": None, "counterfactual_usd": 2.0}])
    assert out["provider_usd"] is None
    assert out["counterfactual_usd"] == pytest.approx(2.0)


@pytest.mark.parametrize("costs", [
    [None], [[]], ["x"], [1.0], [{"provider_usd": 1.0, "counterfactual_usd": 1.0}, None],
    [{"provider_usd": 1.0, "counterfactual_usd": 1.0}, "x"],
])
def test_guard_non_dict_entry_makes_both_none(costs):
    out = _cost_sum(costs)
    assert out["provider_usd"] is None
    assert out["counterfactual_usd"] is None


@pytest.mark.parametrize("empty", [[], None])
def test_guard_empty_makes_both_none(empty):
    out = _cost_sum(empty)
    assert out["provider_usd"] is None
    assert out["counterfactual_usd"] is None


def test_guard_all_present_numbers_sum_and_ints_sum():
    out = _cost_sum([
        {"provider_usd": 1, "counterfactual_usd": 2},
        {"provider_usd": 0.5, "counterfactual_usd": 3},
    ])
    assert out["provider_usd"] is not None and out["counterfactual_usd"] is not None
    assert out["provider_usd"] == pytest.approx(1.5)
    assert out["counterfactual_usd"] == pytest.approx(5.0)


def test_guard_real_zero_stays_zero():
    out = _cost_sum([{"provider_usd": 0.0, "counterfactual_usd": 0.0}])
    assert out["provider_usd"] is not None and out["provider_usd"] == 0.0
    assert out["counterfactual_usd"] is not None and out["counterfactual_usd"] == 0.0


# ---- item 2: report.py path with a config -----------------------------------

# glm: per_token at $2/M input, $10/M output, $0.5/M cache read.
# nopricing: a provider with no pricing at all.
CONFIG = """\
[providers.glm]
driver = "claude"
model = "glm-test"
api_key_env = "G1S_UNSET_KEY_VAR"

[providers.glm.pricing]
kind = "per_token"
input = 2.0
output = 10.0
cache_read = 0.5

[providers.nopricing]
driver = "claude"
model = "nopricing-test"
api_key_env = "G1S_UNSET_KEY_VAR"
"""

TS = 1789700600.0


@pytest.fixture
def cfg(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg"))
    monkeypatch.delenv("SUBAGENT_CONFIG", raising=False)
    monkeypatch.delenv("G1S_UNSET_KEY_VAR", raising=False)
    path = tmp_path / "config.toml"
    path.write_text(CONFIG, encoding="utf-8")
    return path


def _delegation(did, provider, run_id):
    return {
        "kind": "delegation",
        "delegation_id": did,
        "ts": TS,
        "rounds": [{"provider": provider, "run_id": run_id}],
        "reviews": [],
        "cost_total": _cost_sum([None]),  # the real loop output: both None
    }


def _run(run_id, did, provider, usage=None, cost=None):
    return {
        "kind": "run", "run_id": run_id, "delegation_id": did,
        "provider": provider, "lane": provider, "ts": TS,
        "usage": usage if usage is not None else {},
        "cost": cost,
    }


USAGE = {"input": 1_000_000, "output": 100_000, "cache_read": 200_000, "cache_write": 0}
# per_token path in telemetry.cost.provider_costs:
# (1M + 0) * 2 + 0.1M * 10 + 0.2M * 0.5 = 2 + 1 + 0.1 = 3.1
PRICED = 3.1


def test_cost_sum_none_really_is_both_none():
    out = _cost_sum([None])
    assert out["provider_usd"] is None
    assert out["counterfactual_usd"] is None


def test_a_no_pricing_in_config_is_none(cfg):
    recs = [_delegation("d1", "nopricing", "r1"), _run("r1", "d1", "nopricing", USAGE)]
    assert report.worker_usd(cfg, recs) is None


def test_a_runs_cost_null_and_unpriced_provider_is_none(cfg):
    recs = [
        _delegation("d1", "nopricing", "r1"),
        _run("r1", "d1", "nopricing", USAGE, cost={"provider_usd": None}),
    ]
    assert report.worker_usd(cfg, recs) is None


def test_a_delegation_names_no_known_run_is_none(cfg):
    recs = [_delegation("d1", "glm", "missing-run")]
    assert report.worker_usd(cfg, recs) is None


def test_b_config_per_token_prices_the_runs(cfg):
    # The run's recorded cost is null and the delegation total is the real
    # `_cost_sum([None])`, so only the config's per_token rates can price it.
    d = _delegation("d1", "glm", "r1")
    assert d["cost_total"]["provider_usd"] is None
    recs = [d, _run("r1", "d1", "glm", USAGE, cost={"provider_usd": None})]
    out = report.worker_usd(cfg, recs)
    assert out is not None
    assert out > 0
    assert out == pytest.approx(PRICED)


def test_b_two_runs_of_one_delegation_sum(cfg):
    d = _delegation("d1", "glm", "r1")
    d["rounds"].append({"provider": "glm", "run_id": "r2"})
    recs = [d, _run("r1", "d1", "glm", USAGE), _run("r2", "d1", "glm", USAGE)]
    out = report.worker_usd(cfg, recs)
    assert out is not None
    assert out == pytest.approx(2 * PRICED)


def test_c_one_priced_one_unknown_is_none(cfg):
    recs = [
        _delegation("d1", "glm", "r1"),
        _run("r1", "d1", "glm", USAGE),
        _delegation("d2", "nopricing", "r2"),
        _run("r2", "d2", "nopricing", USAGE),
    ]
    assert report.worker_usd(cfg, recs) is None


def test_c_order_independent(cfg):
    recs = [
        _delegation("d2", "nopricing", "r2"),
        _run("r2", "d2", "nopricing", USAGE),
        _delegation("d1", "glm", "r1"),
        _run("r1", "d1", "glm", USAGE),
    ]
    assert report.worker_usd(cfg, recs) is None


def test_d_delegation_fields_unpriced_gives_none(cfg):
    delegations = [_delegation("d1", "nopricing", "r1")]
    runs = [_run("r1", "d1", "nopricing", USAGE)]
    fields = bench_run.delegation_fields(delegations, runs, config_path=cfg)
    assert fields["worker_usd"] is None
    assert fields["counterfactual_usd"] is None


def test_d_delegation_fields_priced_is_positive_and_counterfactual_none(cfg):
    delegations = [_delegation("d1", "glm", "r1")]
    runs = [_run("r1", "d1", "glm", USAGE)]
    fields = bench_run.delegation_fields(delegations, runs, config_path=cfg)
    assert fields["worker_usd"] is not None
    assert fields["worker_usd"] == pytest.approx(PRICED)
    assert fields["counterfactual_usd"] is None


def test_d_delegation_fields_mixed_is_none(cfg):
    delegations = [_delegation("d1", "glm", "r1"), _delegation("d2", "nopricing", "r2")]
    runs = [_run("r1", "d1", "glm", USAGE), _run("r2", "d2", "nopricing", USAGE)]
    fields = bench_run.delegation_fields(delegations, runs, config_path=cfg)
    assert fields["worker_usd"] is None
