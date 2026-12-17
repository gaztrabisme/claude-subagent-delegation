"""SV-92 acceptance tests: quota closure by group and a money object per lane.

Spec: wiki/status/adlc-kit/K4/SV-92-SPEC.md (S1-S5). Offline: agy never runs, the
real `agy` reader is replaced at `lane_status._run_agy_usage` (the seam the
gemini_usage_wire tests use), so the real reader, parser, stop rule and cache
all run. Locked: do not edit.

Reading of the spec that these tests pin (where the spec is silent):
- The quota money object of an antigravity lane is filled by the refresh
  (`probe_stale_lanes` / `subagent lanes --probe`), which is the only path that
  reads agy; plain `subagent lanes` never runs agy.
- An antigravity lane with no usage reading gets {"kind": "unknown"}.
- A lane whose model matches no group is judged by the "Gemini Models" group
  (S1), for closure and for its money object.
- In the text view the money column is the last column of the lane's row.
"""
from __future__ import annotations

import copy
import json
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from subagent import cli, config, lane_status
from subagent.lane_state import LaneState
from subagent.lane_status import (
    LaneStatusStore,
    probe_stale_lanes,
    reset_gemini_usage_cache,
)

from .conftest import make_settings, write_config
from .test_lane_status import _trace_run_line


def _iso(dt: datetime) -> str:
    return dt.strftime("%Y-%m-%dT%H:%M:%SZ")


_NOW = datetime.now(UTC)
G_WEEK_RESET = _iso(_NOW + timedelta(hours=2))
G_5H_RESET = _iso(_NOW + timedelta(hours=1))
C_WEEK_RESET = _iso(_NOW + timedelta(hours=5))
C_5H_RESET = _iso(_NOW + timedelta(hours=3))


def _bucket(kind: str, prefix: str, fraction: float, reset: str) -> dict:
    window = "weekly" if kind == "weekly" else "5h"
    return {
        "id": f"{prefix}-{window}",
        "name": "Weekly Limit Remaining" if kind == "weekly" else "Five Hour Limit Remaining",
        "window": window,
        "remaining_fraction": fraction,
        "reset_time": reset,
    }


def usage_obj(g_week: float, g_5h: float, c_week: float, c_5h: float) -> dict:
    """An agy /usage report with the Gemini group and the Claude and GPT group."""
    return {
        "conversation_id": "",
        "status": "SUCCESS",
        "response": "",
        "command": {"name": "usage", "data": {"groups": [
            {
                "name": "Gemini Models",
                "description": (
                    "Models within this group: Gemini 4 Neon, Gemini 4 Carbon, Gemini 4 Hydrogen, "
                    "Orchestrator (Neon), Orchestrator (Carbon), Orchestrator (Argon)"
                ),
                "buckets": [
                    _bucket("weekly", "gemini", g_week, G_WEEK_RESET),
                    _bucket("5h", "gemini", g_5h, G_5H_RESET),
                ],
            },
            {
                "name": "Claude and GPT models",
                "description": "Models within this group: Claude Opus 5.5, Claude Sonnet 5.5",
                "buckets": [
                    _bucket("weekly", "claude", c_week, C_WEEK_RESET),
                    _bucket("5h", "claude", c_5h, C_5H_RESET),
                ],
            },
        ]}},
    }


GEMINI_SPENT = usage_obj(0.0, 0.7, 1.0, 1.0)
CLAUDE_SPENT = usage_obj(1.0, 1.0, 0.0, 0.9)
CLAUDE_5H_SPENT = usage_obj(1.0, 1.0, 0.9, 0.05)
BOTH_HEALTHY = usage_obj(1.0, 1.0, 1.0, 1.0)
BOTH_SPENT = usage_obj(0.0, 0.7, 0.0, 0.9)

NEON, OPUS, MYSTERY = "agy-neon", "agy-opus", "agy-mystery"


class Agy:
    """Stands in for lane_status._run_agy_usage (the real agy child)."""

    def __init__(self, obj=None, error=None):
        self.obj, self.error, self.calls = obj, error, 0

    def __call__(self, argv, **kwargs):
        self.calls += 1
        if self.error is not None:
            raise self.error
        return json.dumps(self.obj)


class Probes:
    def __call__(self, settings, cfg, **kw):
        return {"ok": True, "output_tokens": 1, "ttft_seconds": 0.1, "wall_seconds": 0.1}


@pytest.fixture(autouse=True)
def fresh_cache(monkeypatch):
    monkeypatch.setattr(sys, "platform", "darwin")
    reset_gemini_usage_cache()
    yield
    reset_gemini_usage_cache()


def _bin(tmp_path: Path, name: str) -> str:
    d = tmp_path / "bin"
    d.mkdir(exist_ok=True)
    p = d / name
    marker = tmp_path / f"{name}.ran"
    p.write_text(
        f"#!{sys.executable}\nfrom pathlib import Path\nPath({str(marker)!r}).write_text('x')\n",
        encoding="utf-8",
    )
    p.chmod(0o755)
    return str(p)


def _agy_lane(tmp_path: Path, model: str) -> dict:
    return {"driver": "antigravity", "vendor": "gemini", "binary": _bin(tmp_path, "agy"),
            "model": model, "network_allow": ["generativelanguage.googleapis.com"]}


def _agy_providers(tmp_path: Path) -> dict:
    return {
        NEON: _agy_lane(tmp_path, "gemini-4-neon"),
        OPUS: _agy_lane(tmp_path, "claude-opus-5-5"),
        MYSTERY: _agy_lane(tmp_path, "mystery-model-9"),
    }


def _setup(tmp_path, monkeypatch, agy):
    settings = make_settings(tmp_path, providers=_agy_providers(tmp_path))
    store = LaneStatusStore(settings.session_root)
    monkeypatch.setattr(lane_status, "_run_agy_usage", agy)
    return settings, store


def _refresh(settings, store):
    return probe_stale_lanes(settings, store, Probes())


def _closed(settings, lane):
    return LaneState(settings.session_root).closed(lane)


# ---- S1/S2: closure by group ----------------------------------------------------------------------------------------


def test_gemini_group_spent_closes_the_gemini_lane_and_not_the_claude_lane(tmp_path, monkeypatch):
    settings, store = _setup(tmp_path, monkeypatch, Agy(GEMINI_SPENT))
    snap = _refresh(settings, store)
    assert snap[NEON]["state"] == "closed" and snap[NEON]["source"] == "closure"
    assert _closed(settings, NEON) is not None
    assert snap[OPUS]["state"] != "closed" and snap[OPUS]["closed_until"] is None
    assert _closed(settings, OPUS) is None


def test_claude_group_spent_closes_the_claude_lane_and_not_the_gemini_lane(tmp_path, monkeypatch):
    settings, store = _setup(tmp_path, monkeypatch, Agy(CLAUDE_SPENT))
    snap = _refresh(settings, store)
    assert snap[OPUS]["state"] == "closed" and snap[OPUS]["source"] == "closure"
    assert _closed(settings, OPUS) is not None
    assert snap[NEON]["state"] != "closed" and snap[NEON]["closed_until"] is None
    assert _closed(settings, NEON) is None
    # The unmatched lane is judged by the Gemini group, which has room.
    assert snap[MYSTERY]["state"] != "closed"
    assert _closed(settings, MYSTERY) is None


def test_claude_closure_waits_for_the_claude_group_reset(tmp_path, monkeypatch):
    settings, store = _setup(tmp_path, monkeypatch, Agy(CLAUDE_5H_SPENT))
    snap = _refresh(settings, store)
    assert snap[OPUS]["state"] == "closed"
    until = datetime.fromisoformat(snap[OPUS]["closed_until"])
    expected = datetime.fromisoformat(C_5H_RESET.replace("Z", "+00:00"))
    assert abs((until - expected).total_seconds()) < 2
    assert _closed(settings, NEON) is None


def test_unmatched_model_keeps_the_old_behaviour_the_gemini_group_decides(tmp_path, monkeypatch):
    settings, store = _setup(tmp_path, monkeypatch, Agy(GEMINI_SPENT))
    snap = _refresh(settings, store)
    assert snap[MYSTERY]["state"] == "closed"
    assert _closed(settings, MYSTERY) is not None


def test_both_groups_spent_closes_every_lane(tmp_path, monkeypatch):
    settings, store = _setup(tmp_path, monkeypatch, Agy(BOTH_SPENT))
    snap = _refresh(settings, store)
    for lane in (NEON, OPUS, MYSTERY):
        assert snap[lane]["state"] == "closed"


def test_both_groups_healthy_closes_nothing(tmp_path, monkeypatch):
    settings, store = _setup(tmp_path, monkeypatch, Agy(BOTH_HEALTHY))
    snap = _refresh(settings, store)
    for lane in (NEON, OPUS, MYSTERY):
        assert snap[lane]["state"] != "closed"
        assert _closed(settings, lane) is None


@pytest.mark.parametrize("failure", [
    Agy(error=FileNotFoundError("agy")),
    Agy(error=TimeoutError("slow")),
])
def test_a_missing_reading_closes_nothing(tmp_path, monkeypatch, failure):
    settings, store = _setup(tmp_path, monkeypatch, failure)
    snap = _refresh(settings, store)
    assert failure.calls >= 1
    for lane in (NEON, OPUS, MYSTERY):
        assert snap[lane]["state"] != "closed"
        assert _closed(settings, lane) is None


def test_a_closure_is_never_shortened_by_a_group_stop(tmp_path, monkeypatch):
    settings, store = _setup(tmp_path, monkeypatch, Agy(GEMINI_SPENT))
    until = datetime.now().astimezone() + timedelta(hours=10)
    LaneState(settings.session_root).close(NEON, until, "gemini_quota", "earlier, longer stop")
    before = _closed(settings, NEON)
    _refresh(settings, store)
    assert _closed(settings, NEON) == before


def test_a_healthy_reading_never_reopens_a_closed_lane(tmp_path, monkeypatch):
    settings, store = _setup(tmp_path, monkeypatch, Agy(BOTH_HEALTHY))
    until = datetime.now().astimezone() + timedelta(hours=3)
    LaneState(settings.session_root).close(OPUS, until, "gemini_quota", "earlier stop")
    before = _closed(settings, OPUS)
    snap = _refresh(settings, store)
    assert _closed(settings, OPUS) == before
    assert snap[OPUS]["state"] == "closed"


def test_a_stop_in_one_group_does_not_reopen_or_touch_a_lane_of_the_other(tmp_path, monkeypatch):
    settings, store = _setup(tmp_path, monkeypatch, Agy(GEMINI_SPENT))
    until = datetime.now().astimezone() + timedelta(hours=3)
    LaneState(settings.session_root).close(OPUS, until, "gemini_quota", "claude stop")
    before = _closed(settings, OPUS)
    _refresh(settings, store)
    assert _closed(settings, OPUS) == before


# ---- S3: money objects ------------------------------------------------------------------------------------------------


def test_quota_money_for_a_gemini_lane_comes_from_the_gemini_group(tmp_path, monkeypatch):
    settings, store = _setup(tmp_path, monkeypatch, Agy(GEMINI_SPENT))
    snap = _refresh(settings, store)
    assert snap[NEON]["money"] == {
        "kind": "quota", "group": "Gemini Models",
        "weekly_remaining": 0.0, "weekly_resets_at": G_WEEK_RESET,
        "five_hour_remaining": 0.7, "five_hour_resets_at": G_5H_RESET,
    }


def test_quota_money_for_a_claude_lane_comes_from_its_own_group(tmp_path, monkeypatch):
    settings, store = _setup(tmp_path, monkeypatch, Agy(GEMINI_SPENT))
    snap = _refresh(settings, store)
    assert snap[OPUS]["money"] == {
        "kind": "quota", "group": "Claude and GPT models",
        "weekly_remaining": 1.0, "weekly_resets_at": C_WEEK_RESET,
        "five_hour_remaining": 1.0, "five_hour_resets_at": C_5H_RESET,
    }


def test_quota_money_for_an_unmatched_model_falls_back_to_the_gemini_group(tmp_path, monkeypatch):
    settings, store = _setup(tmp_path, monkeypatch, Agy(GEMINI_SPENT))
    snap = _refresh(settings, store)
    assert snap[MYSTERY]["money"]["kind"] == "quota"
    assert snap[MYSTERY]["money"]["group"] == "Gemini Models"
    assert snap[MYSTERY]["money"]["weekly_remaining"] == 0.0


def test_an_antigravity_lane_with_no_reading_has_unknown_money(tmp_path, monkeypatch):
    settings, store = _setup(tmp_path, monkeypatch, Agy(error=TimeoutError("slow")))
    snap = _refresh(settings, store)
    for lane in (NEON, OPUS, MYSTERY):
        assert snap[lane]["money"] == {"kind": "unknown"}


def _balance_settings(tmp_path: Path, anchor_usd, anchor_at: datetime, lines: list[str]):
    trace = tmp_path / "sessions" / "trace.jsonl"
    trace.parent.mkdir(parents=True, exist_ok=True)
    trace.write_text("\n".join(lines) + "\n", encoding="utf-8")
    providers = {
        "funded": {
            "driver": "claude", "base_url": "https://api.example.test", "model": "m-test",
            "api_key_env": "SV92_FUNDED_KEY",
            "balance": {"anchor_usd": anchor_usd, "anchor_at": _iso(anchor_at)},
        },
        "other": {
            "driver": "claude", "base_url": "https://api.example.test", "model": "m-test",
            "api_key_env": "SV92_OTHER_KEY",
        },
    }
    return make_settings(tmp_path, providers=providers, trace=str(trace))


_CLOCK = datetime(2026, 11, 24, 12, 0, tzinfo=UTC)


def _ts(day: int, hour: int = 12) -> float:
    return datetime(2026, 11, day, hour, 0, tzinfo=UTC).timestamp()


def test_balance_money_counts_spend_after_the_anchor_only(tmp_path):
    anchor_at = datetime(2026, 11, 10, 0, 0, tzinfo=UTC)
    settings = _balance_settings(tmp_path, 20.0, anchor_at, [
        _trace_run_line(ts=_ts(5), lane="funded", run_id="before", provider_usd=3.0),
        _trace_run_line(ts=_ts(12), lane="funded", run_id="after-1", provider_usd=1.25),
        _trace_run_line(ts=_ts(20, 18), lane="funded", run_id="after-2", provider_usd=0.75),
        _trace_run_line(ts=_ts(20, 18), lane="other", run_id="elsewhere", provider_usd=9.0),
    ])
    snap = LaneStatusStore(settings.session_root).snapshot(settings, now=_CLOCK)
    money = snap["funded"]["money"]
    assert money["kind"] == "balance"
    assert money["anchor_usd"] == pytest.approx(20.0)
    assert datetime.fromisoformat(str(money["anchor_at"]).replace("Z", "+00:00")) == anchor_at
    assert money["spent_since_usd"] == pytest.approx(2.0)
    assert money["remaining_usd"] == pytest.approx(18.0)
    assert set(money) == {"kind", "anchor_usd", "anchor_at", "spent_since_usd", "remaining_usd"}
    assert snap["other"]["money"] == {"kind": "unknown"}


def test_balance_money_with_no_spend_since_the_anchor_is_the_anchor(tmp_path):
    anchor_at = datetime(2026, 11, 10, 0, 0, tzinfo=UTC)
    settings = _balance_settings(tmp_path, 20.0, anchor_at, [
        _trace_run_line(ts=_ts(5), lane="funded", run_id="before", provider_usd=3.0),
    ])
    money = LaneStatusStore(settings.session_root).snapshot(settings, now=_CLOCK)["funded"]["money"]
    assert money["spent_since_usd"] == pytest.approx(0.0)
    assert money["remaining_usd"] == pytest.approx(20.0)


def test_balance_remaining_may_go_negative_and_is_not_clamped(tmp_path):
    anchor_at = datetime(2026, 11, 10, 0, 0, tzinfo=UTC)
    settings = _balance_settings(tmp_path, 1.0, anchor_at, [
        _trace_run_line(ts=_ts(12), lane="funded", run_id="a", provider_usd=2.0),
        _trace_run_line(ts=_ts(13), lane="funded", run_id="b", provider_usd=1.0),
    ])
    money = LaneStatusStore(settings.session_root).snapshot(settings, now=_CLOCK)["funded"]["money"]
    assert money["spent_since_usd"] == pytest.approx(3.0)
    assert money["remaining_usd"] == pytest.approx(-2.0)


def test_local_lane_money(tmp_path):
    providers = {
        "mine": {"driver": "claude", "base_url": "http://127.0.0.1:1", "model": "m-test",
                 "api_key": "local", "local": True},
        "other": {"driver": "claude", "base_url": "https://api.example.test", "model": "m-test",
                  "api_key_env": "SV92_OTHER_KEY"},
    }
    settings = make_settings(tmp_path, providers=providers)
    snap = LaneStatusStore(settings.session_root).snapshot(settings)
    assert snap["mine"]["money"] == {"kind": "local", "remaining_usd": None}
    assert snap["other"]["money"] == {"kind": "unknown"}


# ---- S4 / S5: CLI -------------------------------------------------------------------------------------------------------


def _cli_config(tmp_path: Path, monkeypatch, providers: dict, trace: str = "off") -> None:
    session_root = tmp_path / "sessions"
    session_root.mkdir(parents=True, exist_ok=True)
    cfg = write_config(tmp_path / "lanes.toml", {
        "core": {
            "workspace": str(tmp_path), "session_root": str(session_root),
            "default_provider": next(iter(providers)), "trace": trace,
        },
        "providers": providers,
    })
    monkeypatch.setenv(config.CONFIG_ENV, str(cfg))


def _row(out: str, lane: str) -> str:
    rows = [line for line in out.splitlines() if line.startswith(lane + " ")]
    assert len(rows) == 1, out
    return rows[0].rstrip()


def test_text_lanes_shows_the_balance_local_and_dash_money_formats(tmp_path, monkeypatch, capsys):
    now = datetime.now(UTC)
    trace = tmp_path / "sessions" / "trace.jsonl"
    trace.parent.mkdir(parents=True, exist_ok=True)
    trace.write_text("\n".join([
        _trace_run_line(ts=(now - timedelta(hours=3)).timestamp(), lane="funded",
                        run_id="before", provider_usd=5.0),
        _trace_run_line(ts=(now - timedelta(hours=1)).timestamp(), lane="funded",
                        run_id="after", provider_usd=1.5),
    ]) + "\n", encoding="utf-8")
    providers = {
        "funded": {
            "driver": "claude", "base_url": "https://api.example.test", "model": "m-test",
            "api_key_env": "SV92_FUNDED_KEY",
            "balance": {"anchor_usd": 20.0, "anchor_at": _iso(now - timedelta(hours=2))},
        },
        "mine": {"driver": "claude", "base_url": "http://127.0.0.1:1", "model": "m-test",
                 "api_key": "local", "local": True},
        "plain": {"driver": "claude", "base_url": "https://api.example.test", "model": "m-test",
                  "api_key_env": "SV92_PLAIN_KEY"},
    }
    _cli_config(tmp_path, monkeypatch, providers, trace=str(trace))
    assert cli.main(["lanes"]) == 0
    out = capsys.readouterr().out
    assert _row(out, "funded").endswith("$18.50 left")
    assert _row(out, "mine").endswith(" local")
    assert _row(out, "plain").split()[-1] == "-"


def test_json_lanes_carries_money_on_every_lane(tmp_path, monkeypatch, capsys):
    providers = {
        "mine": {"driver": "claude", "base_url": "http://127.0.0.1:1", "model": "m-test",
                 "api_key": "local", "local": True},
        "plain": {"driver": "claude", "base_url": "https://api.example.test", "model": "m-test",
                  "api_key_env": "SV92_PLAIN_KEY"},
    }
    _cli_config(tmp_path, monkeypatch, providers)
    assert cli.main(["lanes", "--json"]) == 0
    data = json.loads(capsys.readouterr().out)
    assert data["mine"]["money"] == {"kind": "local", "remaining_usd": None}
    assert data["plain"]["money"] == {"kind": "unknown"}


def _agy_cli(tmp_path, monkeypatch, agy):
    _cli_config(tmp_path, monkeypatch, _agy_providers(tmp_path))
    monkeypatch.setattr(lane_status, "_run_agy_usage", agy)
    monkeypatch.setattr(cli, "_prompt_turn", Probes())


def test_text_lanes_probe_shows_the_quota_money_format(tmp_path, monkeypatch, capsys):
    reading = usage_obj(0.35, 0.7, 0.5, 0.6)
    _agy_cli(tmp_path, monkeypatch, Agy(reading))
    assert cli.main(["lanes", "--probe"]) == 0
    out = capsys.readouterr().out
    assert _row(out, NEON).endswith("quota w=35% 5h=70%")
    assert _row(out, OPUS).endswith("quota w=50% 5h=60%")
    assert _row(out, MYSTERY).endswith("quota w=35% 5h=70%")


def test_json_lanes_probe_carries_each_lanes_own_group(tmp_path, monkeypatch, capsys):
    _agy_cli(tmp_path, monkeypatch, Agy(GEMINI_SPENT))
    assert cli.main(["lanes", "--probe", "--json"]) == 0
    data = json.loads(capsys.readouterr().out)
    assert data[NEON]["money"]["group"] == "Gemini Models"
    assert data[NEON]["money"]["weekly_remaining"] == 0.0
    assert data[OPUS]["money"]["group"] == "Claude and GPT models"
    assert data[OPUS]["money"]["weekly_remaining"] == 1.0
    assert data[NEON]["state"] == "closed" and data[OPUS]["state"] != "closed"


def test_no_credential_value_appears_in_the_json_output(tmp_path, monkeypatch, capsys):
    secrets = {
        "SV92_FAKE_API_KEY": "sk-sv92-not-a-real-key-0001",
        "SV92_FAKE_TOKEN": "tok-sv92-not-a-real-token-0002",
        "FUNDED_KEY": "sk-sv92-funded-0003",
    }
    for name, value in secrets.items():
        monkeypatch.setenv(name, value)
    providers = {
        **_agy_providers(tmp_path),
        "funded": {
            "driver": "claude", "base_url": "https://api.example.test", "model": "m-test",
            "api_key_env": "FUNDED_KEY",
            "balance": {"anchor_usd": 20.0, "anchor_at": "2026-11-10T00:00:00Z"},
        },
    }
    _cli_config(tmp_path, monkeypatch, providers)
    monkeypatch.setattr(lane_status, "_run_agy_usage", Agy(copy.deepcopy(GEMINI_SPENT)))
    monkeypatch.setattr(cli, "_prompt_turn", Probes())
    assert cli.main(["lanes", "--probe", "--json"]) == 0
    out = capsys.readouterr().out
    data = json.loads(out)
    assert all(isinstance(data[lane].get("money"), dict) for lane in data)
    for value in secrets.values():
        assert value not in out
