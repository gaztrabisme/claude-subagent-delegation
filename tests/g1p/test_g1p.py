"""G1p acceptance: Fable 5.2 priced; the meter never reports a null total (tests/g1p/SPEC.md)."""

from __future__ import annotations

import datetime as dt
import importlib.util
import json
import tomllib
from pathlib import Path
from typing import Any

import pytest

from tests.m0._synth import assistant_record, make_usage, write_session

REPO_ROOT = Path(__file__).resolve().parents[2]
PRICING = REPO_ROOT / "src" / "subagent" / "pricing.toml"
SCRIPT = REPO_ROOT / "scripts" / "coord_meter.py"
FABLE = "claude-fable-5-2"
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


def _meter(coord_meter: Any, tmp_path: Path, records: list[dict[str, Any]]) -> dict[str, Any]:
    write_session(tmp_path, "s1", records)
    return coord_meter.meter(tmp_path, ["s1"], START, END, {}, _real_pricing())


# 1. Price -------------------------------------------------------------------


def test_pricing_file_prices_fable_5_2() -> None:
    entry = _real_pricing()["models"][FABLE]
    assert entry["input"] == 8.00
    assert entry["output"] == 40.00
    assert entry["cache_read_multiplier"] == 0.025


def test_guard_other_prices_unchanged() -> None:
    models = _real_pricing()["models"]
    assert (models["claude-opus-5"]["input"], models["claude-opus-5"]["output"]) == (5.0, 25.0)
    assert (models["claude-sonnet-5"]["input"], models["claude-sonnet-5"]["output"]) == (2.0, 10.0)
    assert (models["claude-haiku-4-5"]["input"], models["claude-haiku-4-5"]["output"]) == (1.0, 5.0)
    assert (models["claude-fable-5-1"]["input"], models["claude-fable-5-1"]["output"]) == (10.0, 50.0)
    mults = _real_pricing()["cache_multipliers"]
    assert (mults["cache_write_5m"], mults["cache_write_1h"], mults["cache_read"]) == (1.25, 2.0, 0.1)


def test_fable_entry_comment_names_claude_api_skill_source() -> None:
    lines = PRICING.read_text(encoding="utf-8").splitlines()
    idx = next(i for i, ln in enumerate(lines) if ln.strip() == f"[models.{FABLE}]")
    block = [lines[idx]]
    i = idx - 1  # comment lines directly above the header
    while i >= 0 and lines[i].lstrip().startswith("#"):
        block.append(lines[i])
        i -= 1
    j = idx + 1  # the entry's own lines, up to the next blank line or table
    while j < len(lines) and lines[j].strip() and not lines[j].lstrip().startswith("["):
        block.append(lines[j])
        j += 1
    comments = " ".join(ln.split("#", 1)[1] for ln in block if "#" in ln)
    assert "claude-api" in comments


def test_meter_prices_fable_5_2_components_exactly(coord_meter: Any, tmp_path: Path) -> None:
    usage = make_usage(
        input_tokens=1_000_000,
        output_tokens=500_000,
        cache_read_input_tokens=2_000_000,
        cache_creation_input_tokens=1_500_000,
        ephemeral_5m=1_000_000,
        ephemeral_1h=500_000,
    )
    report = _meter(
        coord_meter,
        tmp_path,
        [assistant_record(uuid="u1", timestamp="2026-11-25T10:01:00Z", msg_id="m1",
                          model=FABLE, usage=usage)],
    )
    # 1M*8 + 0.5M*40 + 1M*8*1.25 + 0.5M*8*2 + 2M*8*0.025 = 8 + 20 + 10 + 8 + 0.4
    expected = 46.4
    assert round(report["roles"]["coordinator"]["models"][FABLE]["usd"], 6) == expected
    assert round(report["roles"]["coordinator"]["usd"], 6) == expected
    assert round(report["total"]["usd"], 6) == expected
    assert report["total"]["unpriced_models"] == []


def test_meter_fable_5_2_each_component_alone(coord_meter: Any, tmp_path: Path) -> None:
    cases = [
        (make_usage(input_tokens=1_000_000), 8.0),
        (make_usage(output_tokens=1_000_000), 40.0),
        (make_usage(cache_creation_input_tokens=1_000_000, ephemeral_5m=1_000_000), 10.0),
        (make_usage(cache_creation_input_tokens=1_000_000, ephemeral_1h=1_000_000), 16.0),
        (make_usage(cache_read_input_tokens=1_000_000), 0.2),
    ]
    for n, (usage, usd) in enumerate(cases):
        d = tmp_path / f"c{n}"
        d.mkdir()
        report = _meter(
            coord_meter,
            d,
            [assistant_record(uuid=f"u{n}", timestamp="2026-11-25T10:01:00Z", msg_id=f"m{n}",
                              model=FABLE, usage=usage)],
        )
        assert round(report["total"]["usd"], 6) == usd, n


# 2. Never a null total ------------------------------------------------------


def _mixed(coord_meter: Any, tmp_path: Path) -> dict[str, Any]:
    return _meter(
        coord_meter,
        tmp_path,
        [
            assistant_record(uuid="u1", timestamp="2026-11-25T10:01:00Z", msg_id="m1",
                             model="claude-opus-5",
                             usage=make_usage(input_tokens=1_000_000, output_tokens=100_000)),
            assistant_record(uuid="u2", timestamp="2026-11-25T10:02:00Z", msg_id="m2",
                             model="claude-unknown-9",
                             usage=make_usage(input_tokens=3_000_000, output_tokens=200_000)),
        ],
    )


def test_unpriced_model_total_is_priced_part_and_listed(coord_meter: Any, tmp_path: Path) -> None:
    report = _mixed(coord_meter, tmp_path)
    priced = 1.0 * 5.0 + 0.1 * 25.0  # 7.5
    role = report["roles"]["coordinator"]
    assert round(role["usd"], 6) == priced
    assert role["unpriced_models"] == ["claude-unknown-9"]
    assert round(report["total"]["usd"], 6) == priced
    assert report["total"]["unpriced_models"] == ["claude-unknown-9"]
    assert role["models"]["claude-unknown-9"]["usd"] is None


def test_unpriced_model_tokens_still_counted(coord_meter: Any, tmp_path: Path) -> None:
    report = _mixed(coord_meter, tmp_path)
    assert report["total"]["tokens"]["input"] == 4_000_000
    assert report["total"]["tokens"]["output"] == 300_000
    assert report["roles"]["coordinator"]["models"]["claude-unknown-9"]["input"] == 3_000_000


def test_only_unpriced_model_gives_zero_not_null(coord_meter: Any, tmp_path: Path) -> None:
    report = _meter(
        coord_meter,
        tmp_path,
        [assistant_record(uuid="u1", timestamp="2026-11-25T10:01:00Z", msg_id="m1",
                          model="claude-unknown-9", usage=make_usage(input_tokens=10, output_tokens=5))],
    )
    assert report["total"]["usd"] == 0
    assert report["total"]["unpriced_models"] == ["claude-unknown-9"]


def test_unpriced_models_sorted_and_per_role(coord_meter: Any, tmp_path: Path) -> None:
    report = _meter(
        coord_meter,
        tmp_path,
        [
            assistant_record(uuid="u1", timestamp="2026-11-25T10:01:00Z", msg_id="m1",
                             model="zeta-model", usage=make_usage(input_tokens=10)),
            assistant_record(uuid="u2", timestamp="2026-11-25T10:02:00Z", msg_id="m2",
                             model="alpha-model", usage=make_usage(input_tokens=10)),
        ],
    )
    assert report["total"]["unpriced_models"] == ["alpha-model", "zeta-model"]
    assert report["roles"]["coordinator"]["unpriced_models"] == ["alpha-model", "zeta-model"]


def test_all_priced_gives_empty_unpriced_list(coord_meter: Any, tmp_path: Path) -> None:
    report = _meter(
        coord_meter,
        tmp_path,
        [assistant_record(uuid="u1", timestamp="2026-11-25T10:01:00Z", msg_id="m1",
                          model="claude-opus-5", usage=make_usage(input_tokens=1_000_000))],
    )
    assert report["roles"]["coordinator"]["unpriced_models"] == []
    assert report["total"]["unpriced_models"] == []
    assert round(report["total"]["usd"], 6) == 5.0


def test_guard_cli_json_carries_unpriced_models(coord_meter: Any, tmp_path: Path, capsys: Any) -> None:
    write_session(tmp_path, "s1", [
        assistant_record(uuid="u1", timestamp="2026-11-25T10:01:00Z", msg_id="m1",
                         model="claude-unknown-9", usage=make_usage(input_tokens=10)),
    ])
    rc = coord_meter.main(["--projects-dir", str(tmp_path), "--session", "s1",
                           "--start", "2026-11-25T10:00:00Z", "--end", "2026-11-25T10:30:00Z"])
    assert rc == 0
    out = json.loads(capsys.readouterr().out)
    assert out["total"]["unpriced_models"] == ["claude-unknown-9"]


# 3. Dashboard ---------------------------------------------------------------


def _spend(tmp_path: Path, **total_over: Any) -> dict[str, Any]:
    from tests.owner_dash._helpers import FIX, load, ok_run, rows_by

    meter = json.loads((FIX / "meter.json").read_text(encoding="utf-8"))
    meter["total"].update(total_over)
    path = tmp_path / "meter.json"
    path.write_text(json.dumps(meter), encoding="utf-8")
    out = tmp_path / "out"
    ok_run(out, meter=path)
    return rows_by(load(out, "scorecard"), "id")["spend"]


@pytest.mark.skipif(not (Path(__file__).resolve().parents[2] / "scripts/owner_dashboard.py").is_file(), reason="Private owner dashboard omitted from the public export")
def test_dashboard_spend_note_names_unpriced_models(tmp_path: Path) -> None:
    row = _spend(tmp_path, unpriced_models=["claude-unknown-9"])
    assert "claude-unknown-9 unpriced" in row["note"]
    assert row["value"] == 12.35  # the priced part is still shown


@pytest.mark.skipif(not (Path(__file__).resolve().parents[2] / "scripts/owner_dashboard.py").is_file(), reason="Private owner dashboard omitted from the public export")
def test_dashboard_spend_note_names_several_unpriced_models(tmp_path: Path) -> None:
    row = _spend(tmp_path, unpriced_models=["alpha-model", "zeta-model"])
    assert "alpha-model" in row["note"] and "zeta-model" in row["note"]
    assert "unpriced" in row["note"]


@pytest.mark.skipif(not (Path(__file__).resolve().parents[2] / "scripts/owner_dashboard.py").is_file(), reason="Private owner dashboard omitted from the public export")
def test_guard_dashboard_spend_note_unchanged_when_all_priced(tmp_path: Path) -> None:
    for over in ({}, {"unpriced_models": []}):
        d = tmp_path / ("a" if not over else "b")
        d.mkdir()
        row = _spend(d, **over)
        assert row["note"] == "12.3M tokens"
        assert "unpriced" not in row["note"]
