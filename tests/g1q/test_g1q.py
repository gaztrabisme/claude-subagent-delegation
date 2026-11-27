"""G1q acceptance: Haiku 5.5 priced with its prompt-size tiers (tests/g1q/SPEC.md)."""

from __future__ import annotations

import datetime as dt
import importlib.util
import tomllib
from pathlib import Path
from typing import Any

import pytest

from subagent.providers.base import PricingSpec, ProviderConfig
from subagent.telemetry import cost
from tests.m0._synth import assistant_record, make_usage, write_session

REPO_ROOT = Path(__file__).resolve().parents[2]
PRICING = REPO_ROOT / "src" / "subagent" / "pricing.toml"
SCRIPT = REPO_ROOT / "scripts" / "coord_meter.py"
HAIKU = "claude-haiku-5-5"
HAIKU_DATED = "claude-haiku-5-5-20260401"
START = dt.datetime(2026, 11, 25, 10, 0, tzinfo=dt.UTC)
END = dt.datetime(2026, 11, 25, 10, 30, tzinfo=dt.UTC)
THRESHOLD = 100_000
SHORT = {"input": 0.10, "output": 0.50}
LONG = {"input": 0.50, "output": 2.50}


@pytest.fixture
def coord_meter() -> Any:
    spec = importlib.util.spec_from_file_location("coord_meter", SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _real_pricing() -> dict[str, Any]:
    return tomllib.loads(PRICING.read_text(encoding="utf-8"))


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


def _meter(coord_meter: Any, tmp_path: Path, rows: list[tuple[str, dict[str, Any]]]) -> dict[str, Any]:
    """rows: (model, usage) pairs, each its own message."""
    records = [
        assistant_record(uuid=f"u{i}", timestamp=f"2026-11-25T10:0{i + 1}:00Z", msg_id=f"m{i}",
                         model=model, usage=usage)
        for i, (model, usage) in enumerate(rows)
    ]
    write_session(tmp_path, "s1", records)
    return coord_meter.meter(tmp_path, ["s1"], START, END, {}, _real_pricing())


def _expected(rates: dict[str, float], *, inp: int = 0, out: int = 0, read: int = 0,
              w5: int = 0, w1h: int = 0) -> float:
    r = rates["input"]
    return (inp * r + out * rates["output"] + read * r * 0.1 + w5 * r * 1.25 + w1h * r * 2.0) / 1e6


def _model_usd(report: dict[str, Any], model: str) -> float:
    return report["roles"]["coordinator"]["models"][model]["usd"]


# 1. Price entry ---------------------------------------------------------------


def test_pricing_file_prices_haiku_5_5_with_long_tier() -> None:
    entry = _real_pricing()["models"][HAIKU]
    assert (entry["input"], entry["output"]) == (0.10, 0.50)
    assert entry["long_prompt_threshold"] == 100000
    assert (entry["long_input"], entry["long_output"]) == (0.50, 2.50)
    assert "cache_read_multiplier" not in entry  # default 0.1x applies


def test_haiku_5_5_entry_comment_names_claude_api_skill_source() -> None:
    assert "claude-api" in _entry_comments(HAIKU)


def test_guard_other_prices_unchanged() -> None:
    models = _real_pricing()["models"]
    assert (models["claude-haiku-4-5"]["input"], models["claude-haiku-4-5"]["output"]) == (1.0, 5.0)
    assert (models["claude-opus-5-5"]["input"], models["claude-opus-5-5"]["output"]) == (4.0, 20.0)
    assert (models["claude-sonnet-5-5"]["input"], models["claude-sonnet-5-5"]["output"]) == (2.0, 10.0)
    assert (models["claude-fable-5-2"]["input"], models["claude-fable-5-2"]["output"]) == (8.0, 40.0)
    assert (models["claude-opus-5"]["input"], models["claude-opus-5"]["output"]) == (5.0, 25.0)
    for name, entry in models.items():
        if name != HAIKU:
            assert "long_prompt_threshold" not in entry


# 2. Meter ---------------------------------------------------------------------


def test_meter_prompt_at_exactly_threshold_uses_normal_rates(coord_meter: Any, tmp_path: Path) -> None:
    usage = make_usage(input_tokens=60_000, output_tokens=1_000, cache_read_input_tokens=30_000,
                       cache_creation_input_tokens=10_000, ephemeral_5m=10_000, ephemeral_1h=0)
    report = _meter(coord_meter, tmp_path, [(HAIKU, usage)])
    want = _expected(SHORT, inp=60_000, out=1_000, read=30_000, w5=10_000)
    assert want == pytest.approx(0.00805)
    assert _model_usd(report, HAIKU) == pytest.approx(want, abs=1e-9)
    assert report["total"]["unpriced_models"] == []


def test_meter_prompt_one_over_threshold_prices_everything_at_long_rates(
    coord_meter: Any, tmp_path: Path
) -> None:
    usage = make_usage(input_tokens=60_000, output_tokens=1_000, cache_read_input_tokens=30_001,
                       cache_creation_input_tokens=10_000, ephemeral_5m=10_000, ephemeral_1h=0)
    report = _meter(coord_meter, tmp_path, [(HAIKU, usage)])
    # input 0.5, output 2.5, cache read 0.1 x 0.5, cache write (5m) 1.25 x 0.5
    want = _expected(LONG, inp=60_000, out=1_000, read=30_001, w5=10_000)
    assert want == pytest.approx(0.04025005)
    assert _model_usd(report, HAIKU) == pytest.approx(want, abs=1e-9)
    assert round(report["total"]["usd"], 6) == round(want, 6)


def test_meter_long_tier_one_hour_cache_write_is_two_times_long_input(
    coord_meter: Any, tmp_path: Path
) -> None:
    usage = make_usage(cache_creation_input_tokens=100_001, ephemeral_5m=0, ephemeral_1h=100_001)
    report = _meter(coord_meter, tmp_path, [(HAIKU, usage)])
    assert _model_usd(report, HAIKU) == pytest.approx(100_001 * 0.50 * 2.0 / 1e6, abs=1e-9)


def test_meter_cache_only_prompt_counts_toward_threshold(coord_meter: Any, tmp_path: Path) -> None:
    over = _meter(coord_meter, tmp_path / "a", [(HAIKU, make_usage(cache_read_input_tokens=100_001))])
    assert _model_usd(over, HAIKU) == pytest.approx(100_001 * 0.50 * 0.1 / 1e6, abs=1e-9)
    at = _meter(coord_meter, tmp_path / "b", [(HAIKU, make_usage(cache_read_input_tokens=100_000))])
    assert _model_usd(at, HAIKU) == pytest.approx(100_000 * 0.10 * 0.1 / 1e6, abs=1e-9)


def test_meter_output_alone_does_not_trigger_long_tier(coord_meter: Any, tmp_path: Path) -> None:
    usage = make_usage(input_tokens=1_000, output_tokens=500_000)
    report = _meter(coord_meter, tmp_path, [(HAIKU, usage)])
    assert _model_usd(report, HAIKU) == pytest.approx(_expected(SHORT, inp=1_000, out=500_000),
                                                      abs=1e-9)


def test_meter_mix_of_short_and_long_messages_sums_to_six_places(
    coord_meter: Any, tmp_path: Path
) -> None:
    short1 = make_usage(input_tokens=50_000, output_tokens=2_000)
    short2 = make_usage(input_tokens=100_000, output_tokens=3_000)  # exactly the threshold
    long1 = make_usage(input_tokens=150_000, output_tokens=4_000)
    long2 = make_usage(input_tokens=1, output_tokens=1_000, cache_read_input_tokens=100_000)
    report = _meter(coord_meter, tmp_path,
                    [(HAIKU, short1), (HAIKU, long1), (HAIKU, short2), (HAIKU, long2)])
    want = (
        _expected(SHORT, inp=50_000, out=2_000)
        + _expected(SHORT, inp=100_000, out=3_000)
        + _expected(LONG, inp=150_000, out=4_000)
        + _expected(LONG, inp=1, out=1_000, read=100_000)
    )
    assert round(_model_usd(report, HAIKU), 6) == round(want, 6)
    assert round(report["total"]["usd"], 6) == round(want, 6)
    # a single aggregate priced at one rate would differ: guards against whole-model tiering
    aggregate_short = _expected(SHORT, inp=300_001, out=10_000, read=100_000)
    assert round(want, 6) != round(aggregate_short, 6)


def test_guard_non_tiered_model_priced_as_before(coord_meter: Any, tmp_path: Path) -> None:
    report = _meter(coord_meter, tmp_path, [("claude-opus-5-5", make_usage(input_tokens=200_000))])
    assert round(report["total"]["usd"], 6) == 0.8  # 200k * $4/M, no tier


def test_meter_dated_haiku_id_is_tiered_the_same(coord_meter: Any, tmp_path: Path) -> None:
    report = _meter(coord_meter, tmp_path, [(HAIKU_DATED, make_usage(input_tokens=200_000))])
    assert round(_model_usd(report, HAIKU_DATED), 6) == 0.1  # 200k * $0.50/M
    assert report["total"]["unpriced_models"] == []
    short = _meter(coord_meter, tmp_path / "s", [(HAIKU_DATED, make_usage(input_tokens=100_000))])
    assert round(_model_usd(short, HAIKU_DATED), 6) == 0.01


def test_meter_bare_haiku_5_is_unpriced(coord_meter: Any, tmp_path: Path) -> None:
    report = _meter(coord_meter, tmp_path, [("claude-haiku-5", make_usage(input_tokens=1_000))])
    assert "claude-haiku-5" in report["total"]["unpriced_models"]
    assert report["roles"]["coordinator"]["models"]["claude-haiku-5"]["usd"] is None


# 3. cost.py -------------------------------------------------------------------
# Rule pinned: cost.py has two shapes. message_usd() sees one parent message's own usage, so
# the prompt size is known and the tier applies per message. price_run() sees a run's
# aggregated tokens (sum over many API calls), so the prompt size of any one call is
# unknown; for claude-haiku-5-5 as counterfactual model it must be unpriced (None), or
# tiered, but never the cheap $0.10 rate on an aggregate that may hold long prompts.


@pytest.fixture
def pricing() -> cost.Pricing:
    return cost.load_pricing(cost.DEFAULT_PRICING, HAIKU)


def test_cost_resolves_haiku_5_5_and_dated_id(pricing: cost.Pricing) -> None:
    assert pricing.resolve(HAIKU) == HAIKU
    assert pricing.resolve(HAIKU_DATED) == HAIKU
    assert pricing.resolve("claude-haiku-5") is None


def test_cost_message_usd_tiers_per_message(pricing: cost.Pricing) -> None:
    at = {"model": HAIKU, "usage": make_usage(input_tokens=100_000, output_tokens=1_000)}
    over = {"model": HAIKU, "usage": make_usage(input_tokens=100_001, output_tokens=1_000)}
    usd_at, unknown_at = cost.message_usd(pricing, at)
    usd_over, unknown_over = cost.message_usd(pricing, over)
    assert not unknown_at and not unknown_over
    assert usd_at == pytest.approx(_expected(SHORT, inp=100_000, out=1_000), abs=1e-9)
    assert usd_over == pytest.approx(_expected(LONG, inp=100_001, out=1_000), abs=1e-9)


def test_cost_message_usd_cache_tokens_count_toward_prompt(pricing: cost.Pricing) -> None:
    msg = {"model": HAIKU, "usage": make_usage(input_tokens=10, cache_read_input_tokens=100_000)}
    usd, _ = cost.message_usd(pricing, msg)
    assert usd == pytest.approx(_expected(LONG, inp=10, read=100_000), abs=1e-9)


def _cfg() -> ProviderConfig:
    return ProviderConfig(name="p", driver="claude", vendor="v",
                          pricing=PricingSpec(kind="local", values={"usd": 0.0}))


def _run_usage(**kw: int) -> dict[str, int]:
    base = {"input": 0, "output": 0, "cache_read": 0, "cache_write": 0, "reasoning": 0}
    return {**base, **kw}


def test_cost_price_run_never_uses_cheap_rate_on_aggregated_long_prompt(
    pricing: cost.Pricing,
) -> None:
    usage = _run_usage(input=1_000_000)  # aggregate over the threshold: prompt size per call unknown
    result = cost.price_run(usage, None, _cfg(), pricing, 0.0)
    cf = result["counterfactual_usd"]
    cheap = 1_000_000 * 0.10 / 1e6
    assert cf is None or cf >= 1_000_000 * 0.50 / 1e6 - 1e-9
    assert cf != cheap
    assert cf != 0.0  # the old "model unknown" fallback must not leak in as free


def test_cost_price_run_cache_heavy_aggregate_is_not_cheap(pricing: cost.Pricing) -> None:
    usage = _run_usage(input=10, output=1_000, cache_read=500_000)
    cf = cost.price_run(usage, None, _cfg(), pricing, 0.0)["counterfactual_usd"]
    assert cf is None or cf >= _expected(LONG, inp=10, out=1_000, read=500_000) - 1e-9


def test_cost_price_run_small_aggregate_priced_cheap_or_unpriced(pricing: cost.Pricing) -> None:
    # Every call's prompt is within the aggregate, so a small aggregate is safely short.
    usage = _run_usage(input=50_000, output=1_000)
    cf = cost.price_run(usage, None, _cfg(), pricing, 0.0)["counterfactual_usd"]
    assert cf is None or cf == pytest.approx(_expected(SHORT, inp=50_000, out=1_000), abs=1e-9)
