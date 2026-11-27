"""G1p round 2 acceptance: Opus 5.5 / Sonnet 5.5 prices and exact-id matching (tests/g1p_r2/SPEC.md)."""

from __future__ import annotations

import datetime as dt
import importlib.util
import tomllib
from pathlib import Path
from typing import Any

import pytest

from subagent.telemetry import cost
from tests.m0._synth import assistant_record, make_usage, write_session

REPO_ROOT = Path(__file__).resolve().parents[2]
PRICING = REPO_ROOT / "src" / "subagent" / "pricing.toml"
SCRIPT = REPO_ROOT / "scripts" / "coord_meter.py"
OPUS55 = "claude-opus-5-5"
SONNET55 = "claude-sonnet-5-5"
START = dt.datetime(2026, 11, 25, 10, 0, tzinfo=dt.UTC)
END = dt.datetime(2026, 11, 25, 10, 30, tzinfo=dt.UTC)


@pytest.fixture
def coord_meter() -> Any:
    spec = importlib.util.spec_from_file_location("coord_meter", SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _real_pricing() -> dict[str, Any]:
    return tomllib.loads(PRICING.read_text(encoding="utf-8"))


def _meter_one(coord_meter: Any, tmp_path: Path, model: str, usage: dict[str, Any]) -> dict[str, Any]:
    write_session(
        tmp_path,
        "s1",
        [assistant_record(uuid="u1", timestamp="2026-11-25T10:01:00Z", msg_id="m1",
                          model=model, usage=usage)],
    )
    return coord_meter.meter(tmp_path, ["s1"], START, END, {}, _real_pricing())


def _entry_comments(name: str) -> str:
    lines = PRICING.read_text(encoding="utf-8").splitlines()
    idx = next(i for i, ln in enumerate(lines) if ln.strip() == f"[models.{name}]")
    block = [lines[idx]]
    i = idx - 1
    while i >= 0 and lines[i].lstrip().startswith("#"):
        block.append(lines[i])
        i -= 1
    j = idx + 1
    while j < len(lines) and lines[j].strip() and not lines[j].lstrip().startswith("["):
        block.append(lines[j])
        j += 1
    return " ".join(ln.split("#", 1)[1] for ln in block if "#" in ln)


# 4. Prices ------------------------------------------------------------------


def test_pricing_file_prices_opus_5_5_and_sonnet_5_5() -> None:
    models = _real_pricing()["models"]
    assert (models[OPUS55]["input"], models[OPUS55]["output"]) == (4.0, 20.0)
    assert models[OPUS55]["cache_read_multiplier"] == 0.05
    assert (models[SONNET55]["input"], models[SONNET55]["output"]) == (2.0, 10.0)
    assert models[SONNET55]["cache_read_multiplier"] == 0.05


def test_guard_existing_prices_unchanged() -> None:
    models = _real_pricing()["models"]
    assert (models["claude-opus-5"]["input"], models["claude-opus-5"]["output"]) == (5.0, 25.0)
    assert (models["claude-sonnet-5"]["input"], models["claude-sonnet-5"]["output"]) == (2.0, 10.0)
    assert "cache_read_multiplier" not in models["claude-opus-5"]
    assert models["claude-fable-5-2"]["input"] == 8.0


@pytest.mark.parametrize("name", [OPUS55, SONNET55])
def test_new_entry_comment_names_claude_api_skill_source(name: str) -> None:
    assert "claude-api" in _entry_comments(name)


def test_meter_prices_opus_5_5_components_exactly(coord_meter: Any, tmp_path: Path) -> None:
    usage = make_usage(
        input_tokens=1_000_000,
        output_tokens=500_000,
        cache_read_input_tokens=2_000_000,
        cache_creation_input_tokens=1_500_000,
        ephemeral_5m=1_000_000,
        ephemeral_1h=500_000,
    )
    report = _meter_one(coord_meter, tmp_path, OPUS55, usage)
    # 1M*4 + 0.5M*20 + 1M*4*1.25 + 0.5M*4*2 + 2M*4*0.05 = 4 + 10 + 5 + 4 + 0.4
    assert round(report["roles"]["coordinator"]["models"][OPUS55]["usd"], 6) == 23.4
    assert round(report["total"]["usd"], 6) == 23.4
    assert report["total"]["unpriced_models"] == []


def test_meter_prices_sonnet_5_5_components_exactly(coord_meter: Any, tmp_path: Path) -> None:
    usage = make_usage(
        input_tokens=1_000_000,
        output_tokens=500_000,
        cache_read_input_tokens=2_000_000,
        cache_creation_input_tokens=1_500_000,
        ephemeral_5m=1_000_000,
        ephemeral_1h=500_000,
    )
    report = _meter_one(coord_meter, tmp_path, SONNET55, usage)
    # 1M*2 + 0.5M*10 + 1M*2*1.25 + 0.5M*2*2 + 2M*2*0.05 = 2 + 5 + 2.5 + 2 + 0.2
    assert round(report["roles"]["coordinator"]["models"][SONNET55]["usd"], 6) == 11.7
    assert round(report["total"]["usd"], 6) == 11.7
    assert report["total"]["unpriced_models"] == []


@pytest.mark.parametrize(
    ("model", "usage_kw", "usd"),
    [
        (OPUS55, {"cache_read_input_tokens": 1_000_000}, 0.2),
        (SONNET55, {"cache_read_input_tokens": 1_000_000}, 0.1),
        (OPUS55, {"input_tokens": 1_000_000}, 4.0),
        (SONNET55, {"output_tokens": 1_000_000}, 10.0),
    ],
)
def test_meter_cache_read_and_single_components(
    coord_meter: Any, tmp_path: Path, model: str, usage_kw: dict[str, int], usd: float
) -> None:
    report = _meter_one(coord_meter, tmp_path, model, make_usage(**usage_kw))
    assert round(report["total"]["usd"], 6) == usd


# 5. Exact-id matching in the meter ------------------------------------------


def test_meter_date_suffix_prices_as_base_entry(coord_meter: Any, tmp_path: Path) -> None:
    model = "claude-opus-5-5-20260401"
    report = _meter_one(coord_meter, tmp_path, model, make_usage(input_tokens=1_000_000))
    assert round(report["roles"]["coordinator"]["models"][model]["usd"], 6) == 4.0
    assert report["total"]["unpriced_models"] == []


def test_meter_date_suffix_on_older_entry_still_priced(coord_meter: Any, tmp_path: Path) -> None:
    model = "claude-opus-5-20260401"
    report = _meter_one(coord_meter, tmp_path, model, make_usage(input_tokens=1_000_000))
    assert round(report["total"]["usd"], 6) == 5.0


def test_meter_opus_5_5_is_not_priced_at_opus_5_rates(coord_meter: Any, tmp_path: Path) -> None:
    report = _meter_one(coord_meter, tmp_path, OPUS55, make_usage(input_tokens=1_000_000))
    assert round(report["total"]["usd"], 6) == 4.0  # not 5.0


@pytest.mark.parametrize("model", ["claude-opus-5-9", "claude-opus-5-beta", "claude-opus-5-5-beta",
                                   "claude-opus-5-5-2026", "claude-opus-5-5-202604011"])
def test_meter_unknown_sibling_or_non_date_suffix_is_unpriced(
    coord_meter: Any, tmp_path: Path, model: str
) -> None:
    report = _meter_one(coord_meter, tmp_path, model, make_usage(input_tokens=1_000_000))
    assert model in report["total"]["unpriced_models"]
    assert model in report["roles"]["coordinator"]["unpriced_models"]
    assert report["roles"]["coordinator"]["models"][model]["usd"] is None


def test_guard_meter_exact_key_still_priced(coord_meter: Any, tmp_path: Path) -> None:
    report = _meter_one(coord_meter, tmp_path, "claude-opus-5", make_usage(input_tokens=1_000_000))
    assert round(report["total"]["usd"], 6) == 5.0
    assert report["total"]["unpriced_models"] == []


# 5b. Same rule in telemetry/cost.py -----------------------------------------


@pytest.fixture
def pricing() -> cost.Pricing:
    return cost.load_pricing(cost.DEFAULT_PRICING, None)


def test_cost_resolve_exact_and_date_suffix(pricing: cost.Pricing) -> None:
    assert pricing.resolve(OPUS55) == OPUS55
    assert pricing.resolve("claude-opus-5-5-20260401") == OPUS55
    assert pricing.resolve("claude-opus-5") == "claude-opus-5"
    assert pricing.resolve("claude-opus-5-20260401") == "claude-opus-5"
    assert pricing.resolve(SONNET55) == SONNET55


@pytest.mark.parametrize("model", ["claude-opus-5-9", "claude-opus-5-beta", "claude-opus-5-5-beta",
                                   "claude-opus-5-5-2026"])
def test_cost_resolve_unknown_sibling_or_non_date_suffix_is_unpriced(
    pricing: cost.Pricing, model: str
) -> None:
    assert pricing.resolve(model) is None


def test_cost_resolve_never_takes_shorter_siblings_price(pricing: cost.Pricing) -> None:
    only_short = cost.Pricing({"models": {"claude-opus-5": {"input": 5.0, "output": 25.0}}},
                              "claude-opus-5")
    assert only_short.resolve(OPUS55) is None


def test_guard_cost_resolve_keeps_context_suffix(pricing: cost.Pricing) -> None:
    assert pricing.resolve("claude-fable-5-1[1m]") == "claude-fable-5-1"


def test_cost_resolve_context_suffix_on_new_model(pricing: cost.Pricing) -> None:
    assert pricing.resolve(OPUS55 + "[1m]") == OPUS55


def test_cost_rates_for_new_models(pricing: cost.Pricing) -> None:
    assert pricing.rates(OPUS55) == pytest.approx((4.0, 20.0, 0.2))
    assert pricing.rates(SONNET55) == pytest.approx((2.0, 10.0, 0.1))
