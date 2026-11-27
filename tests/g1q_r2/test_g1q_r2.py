"""G1q round 2 acceptance: aggregated paths never price a tiered model cheap (SPEC.md).

Counterfactual claude-haiku-5-5 has a 100K-token prompt tier. A run's tokens are summed
over many API calls, so above the threshold the counterfactual is unpriced (None).
Tests marked GUARD pass on the current code and must keep passing.
"""

from __future__ import annotations

import io
import json
from pathlib import Path

import pytest

from subagent import report
from subagent.telemetry import cost

HAIKU = "claude-haiku-5-5"
FIXTURE = Path(__file__).resolve().parents[1] / "fixtures" / "report" / "trace.jsonl"
CHEAP_1M = 1_000_000 * 0.10 / 1e6  # 0.1: the wrong, cheap-rate answer for 1M input
SMALL_USD = 50_000 * 0.10 / 1e6  # 0.005: normal rate for 50K input

CONFIG = """\
[pricing]
counterfactual = "{cf}"

[pricing.models."claude-opus-5"]
input = 5.0
output = 25.0

[pricing.models."claude-haiku-5-5"]
input = 0.10
output = 0.50
long_prompt_threshold = 100000
long_input = 0.50
long_output = 2.50

[providers.omlx]
driver = "claude"
model = "qwen-local"

[providers.omlx.pricing]
kind = "local"
usd = 0
"""


@pytest.fixture
def haiku_pricing() -> cost.Pricing:
    return cost.load_pricing(cost.DEFAULT_PRICING, HAIKU)


def _cfg(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, cf: str) -> None:
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg"))
    p = tmp_path / "config.toml"
    p.write_text(CONFIG.format(cf=cf), encoding="utf-8")
    monkeypatch.setenv("SUBAGENT_CONFIG", str(p))


def _join_run(idx: int, inp: int, out: int = 0) -> dict:
    return {
        "idx": idx, "lane": "omlx", "model": "m", "run_id": f"r{idx}", "agent_id": "a",
        "session_id": "s", "source": "t", "ts": 1789700100.0 + idx, "state": "completed",
        "finish_reason": "completed", "elapsed_seconds": 1.0, "verification_passed": True,
        "error": None, "input": inp, "output": out, "cache_read": 0, "cache_write": 0,
        "duplicate_run_id": False,
    }


def _rows(pricing: cost.Pricing, *sizes: int) -> list[dict]:
    runs = [_join_run(i, n) for i, n in enumerate(sizes)]
    for r in runs:
        r["provider_usd"] = 0.0
    return cost.build_rows(pricing, runs, {}, {}, {})


def _rec(inp: int, stored: object = "absent", run_id: str = "r1") -> dict:
    rec = {
        "kind": "run", "run_id": run_id, "provider": "omlx", "lane": "omlx", "model": "m",
        "ts": 1789700100.0, "state": "completed", "finish_reason": "completed",
        "verification_passed": True,
        "usage": {"input": inp, "output": 0, "cache_read": 0, "cache_write": 0, "turns": 1},
    }
    if stored != "absent":
        rec["cost"] = {"provider_usd": 0.0, "counterfactual_usd": stored, "kind": "local"}
    else:
        rec["cost"] = {"provider_usd": 0.0, "kind": "local"}
    return rec


def _run_row(pricing: cost.Pricing, rec: dict) -> dict:
    return report._run_row(rec, pricing, pricing.resolve(pricing.counterfactual), {})


# (a) a long aggregate is unpriced, never the cheap rate ---------------------------------


def test_build_rows_long_aggregate_counterfactual_is_none(haiku_pricing: cost.Pricing) -> None:
    (row,) = _rows(haiku_pricing, 1_000_000)
    assert row["counterfactual_usd"] is None, row["counterfactual_usd"]
    assert row["counterfactual_usd"] != pytest.approx(CHEAP_1M)


def test_build_rows_long_aggregate_derived_savings_are_unpriced(
    haiku_pricing: cost.Pricing,
) -> None:
    (row,) = _rows(haiku_pricing, 1_000_000)
    assert row["net_saving_usd_excl_provider"] is None
    assert row["net_saving_usd"] is None


@pytest.mark.parametrize("stored", ["absent", None, 0.1])
def test_run_row_long_aggregate_counterfactual_is_none(
    haiku_pricing: cost.Pricing, stored: object
) -> None:
    row = _run_row(haiku_pricing, _rec(1_000_000, stored))
    assert row["counterfactual"] is None, row["counterfactual"]


def test_run_row_long_aggregate_stored_none_not_overwritten_with_cheap(
    haiku_pricing: cost.Pricing,
) -> None:
    row = _run_row(haiku_pricing, _rec(1_000_000, None))
    assert row["counterfactual"] != pytest.approx(CHEAP_1M)
    assert row["counterfactual"] is None


def test_run_row_long_aggregate_counterfactual_usd_is_not_zero(
    haiku_pricing: cost.Pricing,
) -> None:
    row = _run_row(haiku_pricing, _rec(1_000_000, None))
    assert row["counterfactual_usd"] is None
    assert row["net_saving_usd_excl_provider"] is None


# (b) a small aggregate keeps the normal rate -----------------------------------------------


def test_build_rows_small_run_normal_rate(haiku_pricing: cost.Pricing) -> None:
    (row,) = _rows(haiku_pricing, 50_000)
    assert row["counterfactual_usd"] == pytest.approx(SMALL_USD, abs=1e-9)


def test_run_row_small_run_normal_rate(haiku_pricing: cost.Pricing) -> None:
    row = _run_row(haiku_pricing, _rec(50_000, SMALL_USD))
    assert row["counterfactual"] == pytest.approx(SMALL_USD, abs=1e-9)


def test_run_row_small_run_recomputed_when_nothing_stored(haiku_pricing: cost.Pricing) -> None:
    row = _run_row(haiku_pricing, _rec(50_000))
    assert row["counterfactual"] == pytest.approx(SMALL_USD, abs=1e-9)


# (c) an unpriced counterfactual is shown as unpriced, never 0.0 ---------------------------


def test_lane_rows_total_with_unpriced_part_is_not_a_smaller_number(
    haiku_pricing: cost.Pricing,
) -> None:
    rows = _rows(haiku_pricing, 50_000, 1_000_000)
    (lane,) = cost.lane_rows(rows)
    assert lane["counterfactual_usd"] is None
    assert lane["net_saving_usd_excl_provider"] is None


def test_cost_table_shows_unpriced_not_zero_or_partial_sum(haiku_pricing: cost.Pricing) -> None:
    lanes = cost.lane_rows(_rows(haiku_pricing, 50_000, 1_000_000))
    buf = io.StringIO()
    cost.print_table(lanes, out=buf)
    text = buf.getvalue()
    assert "unpriced" in text
    lines = text.splitlines()
    header, body = lines[0].split(), lines[-1].split()
    assert len(header) == len(body)
    cells = dict(zip(header, body, strict=True))
    assert cells["cf_usd"] == "unpriced" and cells["net_excl_prov"] == "unpriced"
    assert "0.01" not in body


def _long_run_trace(tmp_path: Path, *sizes: int) -> Path:
    lines = []
    for i, n in enumerate(sizes):
        rec = _rec(n, run_id=f"run-{i}")
        rec.update(schema=3, agent_id="a", session_id="s", driver="claude", workspace="/w",
                   guard="policy", end_state="done", wall_seconds=1.0, ttft_seconds=0.1,
                   tool_calls=1, guard_verdicts={"allow": 1, "deny": 0, "escalate": 0},
                   ts=1789700100.0 + i)
        lines.append(json.dumps(rec))
    p = tmp_path / "t.jsonl"
    p.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return p


def test_report_json_long_run_counterfactual_is_null_not_zero(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _cfg(tmp_path, monkeypatch, HAIKU)
    trace = _long_run_trace(tmp_path, 1_000_000)
    assert report.main(["--trace", str(trace), "--json"]) == 0
    data = json.loads(capsys.readouterr().out)
    (p,) = data["providers"]
    assert p["counterfactual_usd"] is None
    assert p["saving_usd"] is None


def test_report_json_mixed_runs_total_is_null_not_partial_sum(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _cfg(tmp_path, monkeypatch, HAIKU)
    trace = _long_run_trace(tmp_path, 50_000, 1_000_000)
    assert report.main(["--trace", str(trace), "--json"]) == 0
    (p,) = json.loads(capsys.readouterr().out)["providers"]
    assert p["counterfactual_usd"] is None


def test_report_text_names_unpriced_counterfactual(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _cfg(tmp_path, monkeypatch, HAIKU)
    trace = _long_run_trace(tmp_path, 50_000, 1_000_000)
    assert report.main(["--trace", str(trace)]) == 0
    text = capsys.readouterr().out
    assert "unpriced" in text.lower(), text


def test_report_text_unpriced_not_shown_as_cheap_value(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _cfg(tmp_path, monkeypatch, HAIKU)
    trace = _long_run_trace(tmp_path, 1_000_000)
    report.main(["--trace", str(trace)])
    lane_line = next(ln for ln in capsys.readouterr().out.splitlines() if ln.startswith("omlx"))
    assert "unpriced" in lane_line
    assert "0.10" not in lane_line.split()


# GUARD: the default counterfactual (claude-opus-5) leaves existing outputs unchanged ------


def test_guard_untiered_counterfactual_build_rows_unchanged() -> None:
    pricing = cost.load_pricing(cost.DEFAULT_PRICING, None)
    assert pricing.counterfactual == "claude-opus-5"
    (row,) = _rows(pricing, 1_000_000)
    assert row["counterfactual_usd"] == pytest.approx(5.0)
    (lane,) = cost.lane_rows([row])
    assert lane["counterfactual_usd"] == pytest.approx(5.0)
    buf = io.StringIO()
    cost.print_table([lane], out=buf)
    assert "unpriced" not in buf.getvalue()


def test_guard_untiered_counterfactual_run_row_unchanged() -> None:
    pricing = cost.load_pricing(cost.DEFAULT_PRICING, None)
    row = _run_row(pricing, _rec(1_000_000, 5.0))
    assert row["counterfactual"] == pytest.approx(5.0)
    assert row["counterfactual_usd"] == pytest.approx(5.0)


def test_guard_default_report_json_unchanged(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _cfg(tmp_path, monkeypatch, "claude-opus-5")
    assert report.main(["--trace", str(FIXTURE), "--json"]) == 0
    out = json.loads(capsys.readouterr().out)
    by = {p["provider"]: p for p in out["providers"]}
    assert by["glm"]["counterfactual_usd"] == pytest.approx(22.75)
    assert by["omlx"]["counterfactual_usd"] == pytest.approx(3.75)
    report.main(["--trace", str(FIXTURE)])
    assert "unpriced" not in capsys.readouterr().out.lower()


def test_guard_price_run_long_aggregate_still_none(haiku_pricing: cost.Pricing) -> None:
    from subagent.providers.base import PricingSpec, ProviderConfig

    cfg = ProviderConfig(name="p", driver="claude", vendor="v",
                         pricing=PricingSpec(kind="local", values={"usd": 0.0}))
    usage = {"input": 1_000_000, "output": 0, "cache_read": 0, "cache_write": 0, "reasoning": 0}
    assert cost.price_run(usage, None, cfg, haiku_pricing, 0.0)["counterfactual_usd"] is None
