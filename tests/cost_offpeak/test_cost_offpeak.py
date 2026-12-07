"""COST-OFFPEAK: the DeepSeek off-peak multiplier in price_run. Spec: SPEC.md. Offline."""
from __future__ import annotations

import datetime as dt
import json
import math
import tomllib
from datetime import UTC, datetime
from pathlib import Path

import pytest

from subagent import lane_status, report
from subagent.providers.base import PricingSpec, ProviderConfig
from subagent.telemetry import cost
from subagent.telemetry.trace import SCHEMA

from ..conftest import make_settings
from ..test_lane_status import _trace_run_line

ROOT = Path(__file__).resolve().parents[2]
RATES = {"input": 0.30, "output": 1.20, "cache_read": 0.006}
FULL = 1.506  # 1M input + 1M output + 1M cache_read at RATES
USAGE = {"input": 1_000_000, "output": 1_000_000, "cache_read": 1_000_000,
         "cache_write": 0, "reasoning": 0}


def _t(d: int, h: int, m: int = 0, s: int = 0, month: int = 12) -> float:
    return dt.datetime(2026, month, d, h, m, s, tzinfo=dt.UTC).timestamp()


# 2026-12-04 Fri, 05 Sat, 06 Sun, 07 Mon, 08 Tue.
def _cfg(kind="per_token", **values) -> ProviderConfig:
    return ProviderConfig(name="deepseek", driver="dsh", vendor="deepseek",
                          pricing=PricingSpec(kind=kind, values=values))


def _pricing() -> cost.Pricing:
    return cost.Pricing({
        "cache_multipliers": {"cache_write_5m": 1.25, "cache_write_1h": 2.0, "cache_read": 0.1},
        "models": {"claude-opus-5": {"input": 5.0, "output": 25.0}},
    })


def _price(ts, usage=USAGE, **extra):
    return cost.price_run(usage, None, _cfg(**{**RATES, **extra}), _pricing(), ts)


def _usd(ts, **extra):
    return _price(ts, **extra)["provider_usd"]


# ---------------------------------------------------------------- the window

PEAK = [
    ("mon 02:00", _t(7, 2)),
    ("mon 07:30", _t(7, 7, 30)),
    ("fri 09:00", _t(4, 9)),
    ("tue 01:00:00", _t(8, 1)),
    ("tue 03:59:59", _t(8, 3, 59, 59)),
    ("tue 06:00:00", _t(8, 6)),
    ("tue 09:59:59", _t(8, 9, 59, 59)),
]
OFF = [
    ("mon 00:00", _t(7, 0)),
    ("tue 00:59:59", _t(8, 0, 59, 59)),
    ("tue 04:00:00", _t(8, 4)),
    ("tue 05:59:59", _t(8, 5, 59, 59)),
    ("tue 10:00:00", _t(8, 10)),
    ("mon 12:00", _t(7, 12)),
    ("mon 23:59:59", _t(7, 23, 59, 59)),
    ("sat 00:00", _t(5, 0)),
    ("sat 02:00 (weekend, peak hour)", _t(5, 2)),
    ("sat 07:00 (weekend, peak hour)", _t(5, 7)),
    ("sun 02:00 (weekend, peak hour)", _t(6, 2)),
    ("sun 23:59:59", _t(6, 23, 59, 59)),
]


@pytest.mark.parametrize("label,ts", PEAK, ids=[p[0] for p in PEAK])
def test_peak_keeps_full_price(label, ts):
    assert _usd(ts, offpeak_multiplier=0.5) == pytest.approx(FULL, abs=1e-9)
    assert _price(ts, offpeak_multiplier=0.5)["note"] == "peak"


@pytest.mark.parametrize("label,ts", OFF, ids=[p[0] for p in OFF])
def test_offpeak_and_weekend_priced_at_multiplier(label, ts):
    assert _usd(ts, offpeak_multiplier=0.5) == pytest.approx(FULL * 0.5, abs=1e-9)
    assert _price(ts, offpeak_multiplier=0.5)["note"] == "offpeak"


def test_multiplier_value_is_used_not_a_fixed_half():
    assert _usd(_t(5, 2), offpeak_multiplier=0.25) == pytest.approx(FULL * 0.25, abs=1e-9)
    assert _usd(_t(7, 2), offpeak_multiplier=0.25) == pytest.approx(FULL, abs=1e-9)


def test_explicit_one_changes_nothing():
    for ts in (_t(5, 2), _t(7, 2), _t(7, 12)):
        assert _usd(ts, offpeak_multiplier=1.0) == pytest.approx(FULL, abs=1e-9)


def test_counterfactual_is_never_multiplied():
    base = _price(_t(7, 2))["counterfactual_usd"]
    assert base is not None and base > 0
    for ts in (_t(5, 2), _t(7, 2), _t(7, 12)):
        assert _price(ts, offpeak_multiplier=0.5)["counterfactual_usd"] == base


def test_split_is_not_used_a_run_is_priced_wholly_by_its_end():
    # one run, one price: the end second decides, no blend of the two rates
    assert _usd(_t(8, 4)) == pytest.approx(FULL)  # no key: unchanged anywhere
    assert _usd(_t(8, 4), offpeak_multiplier=0.5) == pytest.approx(FULL * 0.5)
    assert _usd(_t(8, 3, 59, 59), offpeak_multiplier=0.5) == pytest.approx(FULL)


# ---------------------------------------------------------------- no key, no change

def test_no_key_prices_identically_at_every_time():
    for _label, ts in PEAK + OFF:
        got = _price(ts)
        assert got["provider_usd"] == pytest.approx(FULL, abs=1e-9)
        assert got["note"] is None


def test_existing_offpeak_hours_note_behaviour_is_unchanged():
    cfg = _cfg(**RATES, offpeak_hours_utc=[0, 8])
    out = cost.price_run(USAGE, None, cfg, _pricing(), _t(5, 4))
    assert out["note"] == "offpeak" and out["provider_usd"] == pytest.approx(FULL)


def _example_per_token():
    for path in sorted((ROOT / "examples").glob("config.*.toml")):
        data = tomllib.loads(path.read_text(encoding="utf-8"))
        for name, prov in (data.get("providers") or {}).items():
            spec = prov.get("pricing") or {}
            if spec.get("kind") == "per_token":
                yield f"{path.name}:{name}", {k: v for k, v in spec.items() if k != "kind"}


def test_examples_without_the_key_are_unchanged_and_with_it_are_sane():
    seen = 0
    for label, values in _example_per_token():
        seen += 1
        cfg = _cfg(**values)
        weekend = cost.price_run(USAGE, None, cfg, _pricing(), _t(5, 2))["provider_usd"]
        peak = cost.price_run(USAGE, None, cfg, _pricing(), _t(7, 2))["provider_usd"]
        if "offpeak_multiplier" in values:
            m = values["offpeak_multiplier"]
            assert isinstance(m, (int, float)) and 0 < m <= 1, label
            assert weekend == pytest.approx(peak * m), label
        else:
            assert weekend == peak is not None, label
    assert seen >= 1


def test_other_kinds_ignore_the_key():
    for kind, values, credits, want in (
        ("local", {"usd": 0}, None, 0.0),
        ("credits", {"usd_per_credit": 0.01}, 2.5, 0.025),
    ):
        cfg = _cfg(kind, **values, offpeak_multiplier=0.5)
        out = cost.price_run(USAGE, credits, cfg, _pricing(), _t(5, 2))
        assert out["provider_usd"] == pytest.approx(want)
    flat = cost.price_run(USAGE, None, _cfg("flat_plan", monthly_usd=80, offpeak_multiplier=0.5),
                          _pricing(), _t(5, 2))
    assert flat["provider_usd"] is None


# ---------------------------------------------------------------- null stays null

def test_unknown_tokens_stay_null():
    bad = {**USAGE, "input": -1}
    assert _price(_t(5, 2), usage=bad, offpeak_multiplier=0.5)["provider_usd"] is None
    assert _price(_t(7, 2), usage=bad, offpeak_multiplier=0.5)["provider_usd"] is None


def test_missing_rate_stays_null():
    cfg = _cfg(input=0.30, output=1.20, offpeak_multiplier=0.5)
    assert cost.price_run(USAGE, None, cfg, _pricing(), _t(5, 2))["provider_usd"] is None


@pytest.mark.parametrize("bad", [None, 0, 0.0, -0.5, True, False, "0.5", math.nan, math.inf])
@pytest.mark.parametrize("ts", [_t(5, 2), _t(7, 2)], ids=["offpeak", "peak"])
def test_invalid_multiplier_is_unpriced_not_zero_not_full(bad, ts):
    assert _usd(ts, offpeak_multiplier=bad) is None


def test_zero_tokens_off_peak_is_zero_not_null():
    zero = dict.fromkeys(USAGE, 0)
    assert _price(_t(5, 2), usage=zero, offpeak_multiplier=0.5)["provider_usd"] == 0.0


# ---------------------------------------------------------------- schema

def test_schema_and_result_keys_are_additive_only():
    assert SCHEMA == 3
    assert {"provider_usd", "counterfactual_usd", "kind", "note"} <= set(_price(_t(5, 2)))


# ---------------------------------------------------------------- the report

REPORT_CONFIG = """\
[pricing]
counterfactual = "claude-opus-5"

[pricing.cache_multipliers]
cache_write_5m = 1.25
cache_write_1h = 2.0
cache_read = 0.1

[pricing.models."claude-opus-5"]
input = 5.0
output = 25.0

[providers.deepseek]
driver = "dsh"
model = "deepseek-v4-flash"

[providers.deepseek.pricing]
kind = "per_token"
input = 0.30
output = 1.20
cache_read = 0.006
offpeak_multiplier = 0.5
"""


def _run_record(run_id: str, ts: float, provider_usd=None) -> dict:
    return {
        "schema": 3, "ts": ts, "kind": "run", "run_id": run_id, "agent_id": "a", "session_id": "s",
        "model": "deepseek-v4-flash", "lane": "deepseek", "provider": "deepseek",
        "state": "completed", "finish_reason": "completed", "verification_passed": True,
        "usage": {"input": 1_000_000, "output": 1_000_000, "cache_read": 1_000_000,
                  "cache_write": 0, "reasoning": 0, "total": 3_000_000, "turns": 1},
        "cost": {"provider_usd": provider_usd, "counterfactual_usd": 0.0, "kind": "per_token"},
    }


def _report(tmp_path, monkeypatch, records) -> dict:
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg"))
    cfg = tmp_path / "config.toml"
    cfg.write_text(REPORT_CONFIG, encoding="utf-8")
    monkeypatch.setenv("SUBAGENT_CONFIG", str(cfg))
    trace = tmp_path / "trace.jsonl"
    trace.write_text("".join(json.dumps(r) + "\n" for r in records), encoding="utf-8")
    rep = report.build([trace], None, None)
    return {p["provider"]: p for p in rep.providers}["deepseek"]


def test_report_reprices_runs_without_a_recorded_price(tmp_path, monkeypatch):
    got = _report(tmp_path, monkeypatch, [_run_record("peak", _t(7, 2)),
                                          _run_record("wkend", _t(5, 2)),
                                          _run_record("night", _t(7, 12))])
    assert got["provider_usd"] == pytest.approx(FULL + FULL * 0.5 + FULL * 0.5, abs=1e-6)


def test_report_peak_only_is_full_price(tmp_path, monkeypatch):
    got = _report(tmp_path, monkeypatch, [_run_record("peak", _t(7, 2))])
    assert got["provider_usd"] == pytest.approx(FULL, abs=1e-9)


def test_report_keeps_a_recorded_run_end_price(tmp_path, monkeypatch):
    got = _report(tmp_path, monkeypatch, [_run_record("r", _t(5, 2), provider_usd=0.753)])
    assert got["provider_usd"] == pytest.approx(0.753, abs=1e-9)


def test_provider_costs_applies_multiplier_by_record_ts():
    spec = {"kind": "per_token", **RATES, "offpeak_multiplier": 0.5}
    runs = [
        {"lane": "deepseek", "ts": _t(7, 2), "input": 1_000_000, "output": 1_000_000,
         "cache_read": 1_000_000, "cache_write": 0},
        {"lane": "deepseek", "ts": _t(5, 2), "input": 1_000_000, "output": 1_000_000,
         "cache_read": 1_000_000, "cache_write": 0},
    ]
    cost.provider_costs(None, runs, {"deepseek": spec})
    assert runs[0]["provider_usd"] == pytest.approx(FULL, abs=1e-9)
    assert runs[1]["provider_usd"] == pytest.approx(FULL * 0.5, abs=1e-9)


# ---------------------------------------------------------------- the envelope month total

def test_month_spend_follows_the_corrected_run_end_price(tmp_path):
    trace_path = tmp_path / "sessions" / "trace.jsonl"
    trace_path.parent.mkdir(parents=True, exist_ok=True)
    values = {**RATES, "offpeak_multiplier": 0.5}
    providers = {"deepseek": {
        "driver": "claude", "base_url": "https://api.deepseek.com/anthropic",
        "model": "deepseek-v4-flash", "api_key_env": "DEEPSEEK_API_KEY",
        "pricing": {"kind": "per_token", **values},
    }}
    settings = make_settings(tmp_path, providers=providers, trace=str(trace_path))
    lines = []
    for i, ts in enumerate((_t(7, 2), _t(5, 2), _t(7, 12))):
        usd = cost.price_run(USAGE, None, _cfg(**values), _pricing(), ts)["provider_usd"]
        lines.append(_trace_run_line(ts=ts, lane="deepseek", run_id=f"r{i}", provider_usd=usd))
    trace_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    now = datetime(2026, 12, 8, 12, 0, tzinfo=UTC)
    snap = lane_status.LaneStatusStore(settings.session_root).snapshot(settings, now=now)
    assert snap["deepseek"]["spend"]["month_usd"] == pytest.approx(FULL * 2, abs=1e-6)
