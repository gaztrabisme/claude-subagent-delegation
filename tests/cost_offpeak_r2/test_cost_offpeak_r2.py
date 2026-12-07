"""COST-OFFPEAK round 2. Spec: SPEC.md. Offline."""
from __future__ import annotations

import datetime as dt
import math
import os
import time
from datetime import UTC, datetime

import pytest

from subagent import lane_status
from subagent.telemetry import cost

from ..conftest import make_settings
from ..cost_offpeak.test_cost_offpeak import (
    FULL,
    RATES,
    USAGE,
    _cfg,
    _price,
    _pricing,
    _report,
    _run_record,
    _t,
    _usd,
)
from ..test_lane_status import _trace_run_line

HALF = FULL * 0.5
SAT_2 = _t(5, 2)   # Saturday 02:00 UTC: off-peak
MON_2 = _t(7, 2)   # Monday 02:00 UTC: peak

BAD_MULT = [2.0, 1.0001, 1e9, math.nan, math.inf, -math.inf, 0, 0.0, -0.5, True, False,
            "0.5", None]
BAD_IDS = [repr(b) for b in BAD_MULT]


def _run(ts, n=1):
    return {"lane": "deepseek", "ts": ts, "input": 1_000_000 * n, "output": 1_000_000 * n,
            "cache_read": 1_000_000 * n, "cache_write": 0}


# ------------------------------------------------------------ 1. multiplier range

@pytest.mark.parametrize("bad", BAD_MULT, ids=BAD_IDS)
@pytest.mark.parametrize("ts", [SAT_2, MON_2], ids=["offpeak", "peak"])
def test_invalid_multiplier_price_run(bad, ts):
    assert _usd(ts, offpeak_multiplier=bad) is None


@pytest.mark.parametrize("good", [1, 1.0, 0.5, 0.25, 1e-9])
def test_valid_multiplier_price_run(good):
    assert _usd(SAT_2, offpeak_multiplier=good) == pytest.approx(FULL * good, abs=1e-9)
    assert _usd(MON_2, offpeak_multiplier=good) == pytest.approx(FULL, abs=1e-9)


@pytest.mark.parametrize("bad", BAD_MULT, ids=BAD_IDS)
def test_invalid_multiplier_provider_costs(bad):
    spec = {"kind": "per_token", **RATES, "offpeak_multiplier": bad}
    runs = [_run(SAT_2), _run(MON_2)]
    cost.provider_costs(None, runs, {"deepseek": spec})
    assert [r["provider_usd"] for r in runs] == [None, None]


@pytest.mark.parametrize("bad", [2.0, 0.0, -0.5, math.nan])
def test_invalid_multiplier_report(tmp_path, monkeypatch, bad):
    from ..cost_offpeak import test_cost_offpeak as r1
    monkeypatch.setattr(r1, "REPORT_CONFIG",
                        r1.REPORT_CONFIG.replace("offpeak_multiplier = 0.5",
                                                 f"offpeak_multiplier = {_toml(bad)}"))
    got = _report(tmp_path, monkeypatch, [_run_record("a", SAT_2), _run_record("b", MON_2)])
    assert got["provider_usd"] is None


def _toml(v):
    if isinstance(v, float) and math.isnan(v):
        return "nan"
    return repr(v)


# ------------------------------------------------------------ 2. spend cap fails closed

@pytest.mark.parametrize("bad", [b for b in BAD_MULT if b is not None], ids=lambda b: repr(b))
def test_has_price_false_for_invalid_multiplier(bad):
    assert lane_status._has_price(_cfg(**RATES, offpeak_multiplier=bad)) is False


def test_has_price_false_for_none_multiplier():
    assert lane_status._has_price(_cfg(**RATES, offpeak_multiplier=None)) is False


@pytest.mark.parametrize("good", [1, 1.0, 0.5, 1e-9])
def test_has_price_true_for_valid_multiplier(good):
    assert lane_status._has_price(_cfg(**RATES, offpeak_multiplier=good)) is True


def test_has_price_true_without_key():
    assert lane_status._has_price(_cfg(**RATES)) is True


def _month_spend(tmp_path, mult_toml_value, usd):
    trace_path = tmp_path / "sessions" / "trace.jsonl"
    trace_path.parent.mkdir(parents=True, exist_ok=True)
    pricing = {"kind": "per_token", **RATES}
    if mult_toml_value is not None:
        pricing["offpeak_multiplier"] = mult_toml_value
    providers = {"deepseek": {
        "driver": "claude", "base_url": "https://api.deepseek.com/anthropic",
        "model": "deepseek-v4-flash", "api_key_env": "DEEPSEEK_API_KEY", "pricing": pricing,
    }}
    settings = make_settings(tmp_path, providers=providers, trace=str(trace_path))
    lines = [_trace_run_line(ts=_t(7, 2) + i, lane="deepseek", run_id=f"r{i}", provider_usd=usd)
             for i in range(3)]
    trace_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    now = datetime(2026, 12, 8, 12, 0, tzinfo=UTC)
    snap = lane_status.LaneStatusStore(settings.session_root).snapshot(settings, now=now)
    return snap["deepseek"]["spend"]["month_usd"]


@pytest.mark.parametrize("bad", [0, -0.5, 2.0], ids=repr)
def test_snapshot_month_spend_unknown_not_zero_for_invalid_multiplier(tmp_path, bad):
    # what the loop records for such a lane: provider_usd null on every run
    assert _month_spend(tmp_path, bad, None) is None


def test_snapshot_month_spend_still_sums_for_valid_multiplier(tmp_path):
    assert _month_spend(tmp_path, 0.5, 0.753) == pytest.approx(0.753 * 3, abs=1e-6)


def test_snapshot_month_spend_zero_without_runs_priced_lane_is_unchanged(tmp_path):
    assert _month_spend(tmp_path, None, 0.753) == pytest.approx(0.753 * 3, abs=1e-6)


# ------------------------------------------------------------ 3. recorded price kept

def _recorded(ts, usd, **extra):
    r = _run(ts)
    r["cost"] = {"provider_usd": usd, "kind": "per_token"}
    r.update(extra)
    return r


@pytest.mark.parametrize("recorded", [0.753, 0.0, 9.99])
@pytest.mark.parametrize("ts", [SAT_2, MON_2], ids=["offpeak", "peak"])
def test_provider_costs_keeps_recorded_price(recorded, ts):
    spec = {"kind": "per_token", **RATES, "offpeak_multiplier": 0.5}
    runs = [_recorded(ts, recorded)]
    cost.provider_costs(None, runs, {"deepseek": spec})
    assert runs[0]["provider_usd"] == pytest.approx(recorded, abs=1e-9)


def test_provider_costs_keeps_recorded_price_with_invalid_multiplier():
    spec = {"kind": "per_token", **RATES, "offpeak_multiplier": 2.0}
    runs = [_recorded(MON_2, 0.753)]
    cost.provider_costs(None, runs, {"deepseek": spec})
    assert runs[0]["provider_usd"] == pytest.approx(0.753, abs=1e-9)


def test_provider_costs_prices_when_recorded_is_none_or_absent():
    spec = {"kind": "per_token", **RATES, "offpeak_multiplier": 0.5}
    runs = [_recorded(SAT_2, None), _run(SAT_2), _run(MON_2)]
    cost.provider_costs(None, runs, {"deepseek": spec})
    assert [r["provider_usd"] for r in runs] == pytest.approx([HALF, HALF, FULL], abs=1e-9)


def test_report_keeps_recorded_price_peak_and_offpeak(tmp_path, monkeypatch):
    got = _report(tmp_path, monkeypatch, [_run_record("a", MON_2, provider_usd=0.753),
                                          _run_record("b", SAT_2, provider_usd=1.0)])
    assert got["provider_usd"] == pytest.approx(1.753, abs=1e-9)


def test_report_mixes_recorded_and_repriced(tmp_path, monkeypatch):
    got = _report(tmp_path, monkeypatch, [_run_record("a", MON_2, provider_usd=0.753),
                                          _run_record("b", SAT_2)])
    assert got["provider_usd"] == pytest.approx(0.753 + HALF, abs=1e-9)


# ------------------------------------------------------------ 4. unusable ts is peak

NAIVE_SAT = "2026-12-05T02:00:00"
UNUSABLE = [None, "", "garbage", "2026-13-45T99:00:00", math.nan, math.inf, NAIVE_SAT,
            NAIVE_SAT + ".500", "2026-12-05 02:00:00",
            datetime(2026, 12, 5, 2, 0, 0)]
UNUSABLE_IDS = ["None", "empty", "garbage", "badiso", "nan", "inf", "naive", "naive-frac",
                "naive-space", "naive-datetime"]


@pytest.mark.parametrize("ts", UNUSABLE, ids=UNUSABLE_IDS)
def test_price_run_unusable_ts_is_peak(ts):
    out = _price(ts, offpeak_multiplier=0.5)
    assert out["provider_usd"] == pytest.approx(FULL, abs=1e-9)
    assert out["note"] == "peak"


@pytest.mark.parametrize("ts", UNUSABLE, ids=UNUSABLE_IDS)
def test_price_run_unusable_ts_does_not_rescue_invalid_multiplier(ts):
    assert _usd(ts, offpeak_multiplier=2.0) is None


# aware: (value, expected_offpeak)
AWARE = [
    ("2026-12-05T02:00:00Z", True),                 # Sat 02:00Z
    ("2026-12-05T02:00:00+00:00", True),
    ("2026-12-07T02:00:00Z", False),                # Mon 02:00Z
    ("2026-12-07T09:00:00+07:00", False),           # Mon 02:00Z
    ("2026-12-07T05:00:00+07:00", True),            # Sun 22:00Z
    ("2026-12-04T22:00:00-05:00", True),            # Sat 03:00Z
    (datetime(2026, 12, 7, 9, 0, tzinfo=dt.timezone(dt.timedelta(hours=7))), False),
    (datetime(2026, 12, 7, 5, 0, tzinfo=dt.timezone(dt.timedelta(hours=7))), True),
    (datetime(2026, 12, 5, 2, 0, tzinfo=UTC), True),
]


@pytest.fixture(params=["UTC", "Asia/Bangkok", "America/Los_Angeles"])
def host_tz(request):
    old = os.environ.get("TZ")
    os.environ["TZ"] = request.param
    time.tzset()
    yield request.param
    if old is None:
        os.environ.pop("TZ", None)
    else:
        os.environ["TZ"] = old
    time.tzset()


@pytest.mark.parametrize("ts,off", AWARE, ids=[str(a[0]) for a in AWARE])
def test_price_run_aware_ts_is_converted_to_utc(host_tz, ts, off):
    out = _price(ts, offpeak_multiplier=0.5)
    assert out["provider_usd"] == pytest.approx(HALF if off else FULL, abs=1e-9)
    assert out["note"] == ("offpeak" if off else "peak")


def test_price_run_naive_is_peak_in_every_host_tz(host_tz):
    for ts in (NAIVE_SAT, datetime(2026, 12, 5, 2, 0, 0)):
        assert _usd(ts, offpeak_multiplier=0.5) == pytest.approx(FULL, abs=1e-9)


def test_provider_costs_ts_none_is_peak():
    spec = {"kind": "per_token", **RATES, "offpeak_multiplier": 0.5}
    runs = [_run(None)]
    cost.provider_costs(None, runs, {"deepseek": spec})
    assert runs[0]["provider_usd"] == pytest.approx(FULL, abs=1e-9)


def _rec(ts=..., **kw):
    r = _run_record("x", 0.0)
    r.pop("ts")
    if ts is not ...:
        r["ts"] = ts
    r.update(kw)
    return r


REPORT_PEAK = [
    ("missing", ...),
    ("none", None),
    ("garbage", "garbage"),
    ("empty", ""),
    ("naive-sat", NAIVE_SAT),
    ("naive-space", "2026-12-05 02:00:00"),
]


@pytest.mark.parametrize("label,ts", REPORT_PEAK, ids=[p[0] for p in REPORT_PEAK])
def test_report_unusable_ts_is_priced_at_peak(tmp_path, monkeypatch, host_tz, label, ts):
    got = _report(tmp_path, monkeypatch, [_rec(ts)])
    assert got["provider_usd"] == pytest.approx(FULL, abs=1e-9)


@pytest.mark.parametrize("ts,off", [a for a in AWARE if isinstance(a[0], str)],
                         ids=[a[0] for a in AWARE if isinstance(a[0], str)])
def test_report_aware_string_ts_is_converted_to_utc(tmp_path, monkeypatch, host_tz, ts, off):
    got = _report(tmp_path, monkeypatch, [_rec(ts)])
    assert got["provider_usd"] == pytest.approx(HALF if off else FULL, abs=1e-9)


def test_report_unusable_ts_run_does_not_hide_others(tmp_path, monkeypatch):
    got = _report(tmp_path, monkeypatch, [_rec(None), _run_record("n", SAT_2)])
    assert got["provider_usd"] == pytest.approx(FULL + HALF, abs=1e-9)
