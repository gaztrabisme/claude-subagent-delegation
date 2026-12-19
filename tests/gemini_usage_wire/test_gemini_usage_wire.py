"""Pins: gemini_usage is read for antigravity lanes in probe_stale_lanes and closes the lane (spec: SPEC.md). Offline, agy never runs."""
from __future__ import annotations

import copy
import json
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from subagent import lane_status
from subagent.lane_state import LaneState
from subagent.lane_status import (
    LaneStatusStore,
    probe_stale_lanes,
    reset_gemini_usage_cache,
)
from subagent.runs import FAILED, Registry

from ..conftest import make_settings
from ..test_runs import _wait

SAMPLE = json.loads(
    (Path(__file__).parents[1] / "gemini_usage" / "fixtures" / "usage-agy-1.5.json").read_text()
)


def _iso(dt: datetime) -> str:
    return dt.strftime("%Y-%m-%dT%H:%M:%SZ")


def _usage_obj(weekly: float, five: float) -> dict:
    """The real sample with chosen fractions and reset times in the future (2 h weekly, 1 h 5h)."""
    obj = copy.deepcopy(SAMPLE)
    grp = next(g for g in obj["command"]["data"]["groups"] if g["name"] == "Gemini Models")
    now = datetime.now(UTC)
    for b in grp["buckets"]:
        if b["window"] == "weekly":
            b["remaining_fraction"], b["reset_time"] = weekly, _iso(now + timedelta(hours=2))
        else:
            b["remaining_fraction"], b["reset_time"] = five, _iso(now + timedelta(hours=1))
    return obj


LOW_WEEKLY = _usage_obj(0.10, 0.90)   # weekly under 0.25: stop, until the weekly reset
LOW_FIVE = _usage_obj(0.90, 0.05)     # 5h under 0.15: stop, until the 5h reset
HEALTHY = _usage_obj(0.90, 0.90)


class Agy:
    """Stands in for lane_status._run_agy_usage (the real agy child). Records calls."""

    def __init__(self, obj=None, error=None, text=None):
        self.obj, self.error, self.text, self.calls = obj, error, text, 0

    def __call__(self, argv, **kwargs):
        self.calls += 1
        if self.error is not None:
            raise self.error
        return self.text if self.text is not None else json.dumps(self.obj)


class Probes:
    def __init__(self):
        self.prompted: list[str] = []

    def __call__(self, settings, cfg, **kw):
        self.prompted.append(cfg.name)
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


def _providers(tmp_path: Path, antigravity=("gemini", "gemini-neon"), others=True) -> dict:
    out = {
        name: {"driver": "antigravity", "vendor": "gemini", "binary": _bin(tmp_path, "agy"),
               "network_allow": ["generativelanguage.googleapis.com"]}
        for name in antigravity
    }
    if others:
        out["glm"] = {"driver": "claude", "vendor": "zai", "base_url": "http://127.0.0.1:1",
                      "api_key": "k", "binary": _bin(tmp_path, "claude")}
        out["ds"] = {"driver": "dsh", "vendor": "deepseek", "base_url": "http://127.0.0.1:1",
                     "api_key": "k", "binary": _bin(tmp_path, "dsh")}
    return out


def _setup(tmp_path, monkeypatch, agy, **kw):
    settings = make_settings(tmp_path, providers=_providers(tmp_path, **kw))
    store = LaneStatusStore(settings.session_root)
    monkeypatch.setattr(lane_status, "_run_agy_usage", agy)
    return settings, store


def _refresh(settings, store):
    probes = Probes()
    snap = probe_stale_lanes(settings, store, probes)
    return snap, probes


def _until(view) -> datetime:
    return datetime.fromisoformat(view["closed_until"])


# ---- a stop closes the lane ------------------------------------------------------------------------------------------


def test_a_weekly_stop_closes_both_antigravity_lanes_until_the_weekly_reset(tmp_path, monkeypatch):
    settings, store = _setup(tmp_path, monkeypatch, Agy(LOW_WEEKLY))
    snap, _ = _refresh(settings, store)
    weekly_reset = datetime.fromisoformat(
        next(b for g in LOW_WEEKLY["command"]["data"]["groups"] if g["name"] == "Gemini Models"
             for b in g["buckets"] if b["window"] == "weekly")["reset_time"])
    for lane in ("gemini", "gemini-neon"):
        assert snap[lane]["state"] == "closed"
        assert snap[lane]["source"] == "closure"
        assert "weekly" in snap[lane]["reason"].lower()
        assert abs((_until(snap[lane]) - weekly_reset).total_seconds()) < 2


def test_a_five_hour_stop_closes_the_lane_until_the_five_hour_reset(tmp_path, monkeypatch):
    settings, store = _setup(tmp_path, monkeypatch, Agy(LOW_FIVE))
    snap, _ = _refresh(settings, store)
    # Read the reset from the fixture: LOW_FIVE is built at import, minutes before this runs in a full suite.
    five_reset = datetime.fromisoformat(
        next(b for g in LOW_FIVE["command"]["data"]["groups"] if g["name"] == "Gemini Models"
             for b in g["buckets"] if b["window"] != "weekly")["reset_time"])
    assert snap["gemini"]["state"] == "closed"
    assert "5h" in snap["gemini"]["reason"].lower()
    assert abs((_until(snap["gemini"]) - five_reset).total_seconds()) < 120


def test_the_closure_is_in_lane_state_so_dispatch_and_later_snapshots_see_it(tmp_path, monkeypatch):
    settings, store = _setup(tmp_path, monkeypatch, Agy(LOW_WEEKLY))
    _refresh(settings, store)
    entry = LaneState(settings.session_root).closed("gemini")
    assert entry is not None and entry["closed_until"] > datetime.now(UTC)
    again = store.snapshot(settings)
    assert again["gemini"]["state"] == "closed" and again["gemini"]["source"] == "closure"


def test_a_closed_lane_is_not_prompt_probed(tmp_path, monkeypatch):
    settings, store = _setup(tmp_path, monkeypatch, Agy(LOW_WEEKLY))
    _, probes = _refresh(settings, store)
    assert "gemini" not in probes.prompted and "gemini-neon" not in probes.prompted


def test_a_stop_closes_a_freshly_probed_lane_too(tmp_path, monkeypatch):
    """The read happens on every refresh pass, not only when the stored status is stale."""
    settings, store = _setup(tmp_path, monkeypatch, Agy(LOW_WEEKLY))
    store.record_probe("gemini", True)
    assert store.snapshot(settings)["gemini"]["stale"] is False
    snap, _ = _refresh(settings, store)
    assert snap["gemini"]["state"] == "closed"


# ---- no stop, no reading ---------------------------------------------------------------------------------------------


def test_a_healthy_reading_leaves_the_lanes_open(tmp_path, monkeypatch):
    agy = Agy(HEALTHY)
    settings, store = _setup(tmp_path, monkeypatch, agy)
    snap, probes = _refresh(settings, store)
    assert agy.calls >= 1
    for lane in ("gemini", "gemini-neon"):
        assert snap[lane]["state"] != "closed" and snap[lane]["closed_until"] is None
        assert LaneState(settings.session_root).closed(lane) is None
    assert {"gemini", "gemini-neon"} <= set(probes.prompted)


@pytest.mark.parametrize("failure", [
    Agy(error=FileNotFoundError("agy")),
    Agy(error=TimeoutError("slow")),
    Agy(text="not json at all"),
    Agy(text=json.dumps({"status": "ERROR"})),
])
def test_a_none_reading_changes_nothing_and_does_not_crash(tmp_path, monkeypatch, failure):
    settings, store = _setup(tmp_path, monkeypatch, failure)
    before = store.snapshot(settings)
    snap, probes = _refresh(settings, store)
    assert failure.calls >= 1
    for lane in ("gemini", "gemini-neon"):
        assert snap[lane]["state"] != "closed" and snap[lane]["closed_until"] is None
        assert LaneState(settings.session_root).closed(lane) is None
        assert before[lane]["closed_until"] is None
    assert {"gemini", "gemini-neon"} <= set(probes.prompted)


def test_a_none_reading_keeps_an_existing_closure_untouched(tmp_path, monkeypatch):
    settings, store = _setup(tmp_path, monkeypatch, Agy(error=TimeoutError("slow")))
    until = datetime.now().astimezone() + timedelta(hours=3)
    LaneState(settings.session_root).close("gemini", until, "gemini_quota", "earlier stop")
    before = LaneState(settings.session_root).closed("gemini")
    snap, _ = _refresh(settings, store)
    after = LaneState(settings.session_root).closed("gemini")
    assert after == before
    assert snap["gemini"]["state"] == "closed" and "earlier stop" in snap["gemini"]["reason"]


def test_a_healthy_reading_does_not_reopen_a_closure_set_by_something_else(tmp_path, monkeypatch):
    settings, store = _setup(tmp_path, monkeypatch, Agy(HEALTHY))
    until = datetime.now().astimezone() + timedelta(hours=3)
    LaneState(settings.session_root).close("gemini", until, "other_refusal", "a refusal")
    snap, _ = _refresh(settings, store)
    assert LaneState(settings.session_root).closed("gemini") is not None
    assert snap["gemini"]["state"] == "closed"


# ---- only antigravity lanes -------------------------------------------------------------------------------------------


def test_the_reader_is_never_called_when_no_lane_is_antigravity(tmp_path, monkeypatch):
    agy = Agy(LOW_WEEKLY)
    settings, store = _setup(tmp_path, monkeypatch, agy, antigravity=())
    called = []
    monkeypatch.setattr(lane_status, "gemini_usage", lambda *a, **k: called.append(1))
    snap, _ = _refresh(settings, store)
    assert agy.calls == 0 and called == []
    assert snap["glm"]["state"] != "closed" and snap["ds"]["state"] != "closed"


def test_a_stop_closes_only_antigravity_lanes(tmp_path, monkeypatch):
    settings, store = _setup(tmp_path, monkeypatch, Agy(LOW_WEEKLY), antigravity=("gemini",))
    snap, _ = _refresh(settings, store)
    assert snap["gemini"]["state"] == "closed"
    for other in ("glm", "ds"):
        assert snap[other]["state"] != "closed"
        assert LaneState(settings.session_root).closed(other) is None


def test_the_antigravity_check_is_by_driver_not_by_lane_name(tmp_path, monkeypatch):
    settings = make_settings(tmp_path, providers={
        "my-lane": _providers(tmp_path, antigravity=("x",), others=False)["x"],
        "gemini": {"driver": "claude", "vendor": "zai", "base_url": "http://127.0.0.1:1",
                   "api_key": "k", "binary": _bin(tmp_path, "claude")},
    })
    store = LaneStatusStore(settings.session_root)
    monkeypatch.setattr(lane_status, "_run_agy_usage", Agy(LOW_WEEKLY))
    snap, _ = _refresh(settings, store)
    assert snap["my-lane"]["state"] == "closed"
    assert snap["gemini"]["state"] != "closed"


# ---- the 300 s cache --------------------------------------------------------------------------------------------------


def test_two_lanes_in_one_pass_run_agy_once(tmp_path, monkeypatch):
    agy = Agy(HEALTHY)
    settings, store = _setup(tmp_path, monkeypatch, agy)
    _refresh(settings, store)
    assert agy.calls == 1


def test_a_second_refresh_within_300s_does_not_run_agy_again(tmp_path, monkeypatch):
    agy = Agy(HEALTHY)
    settings, store = _setup(tmp_path, monkeypatch, agy)
    _refresh(settings, store)
    _refresh(settings, store)
    assert agy.calls == 1


def test_a_cached_stop_still_closes_a_lane_on_the_second_refresh(tmp_path, monkeypatch):
    agy = Agy(LOW_WEEKLY)
    settings, store = _setup(tmp_path, monkeypatch, agy, antigravity=("gemini",))
    _refresh(settings, store)
    LaneState(settings.session_root).reopen("gemini")
    snap, _ = _refresh(settings, store)
    assert agy.calls == 1
    assert snap["gemini"]["state"] == "closed"


def test_a_refresh_after_300s_asks_agy_again(tmp_path, monkeypatch):
    agy = Agy(HEALTHY)
    settings, store = _setup(tmp_path, monkeypatch, agy)
    _refresh(settings, store)
    assert agy.calls == 1
    stamp, usage = lane_status._gemini_usage_cache
    monkeypatch.setattr(lane_status, "_gemini_usage_cache", (stamp - 301.0, usage))
    _refresh(settings, store)
    assert agy.calls == 2


# ---- nothing automatic at import or start -----------------------------------------------------------------------------


def test_importing_the_modules_runs_no_agy():
    import subprocess
    code = (
        "import subagent.lane_status as ls\n"
        "def boom(*a, **k):\n    raise SystemExit('agy ran')\n"
        "ls._run_agy_usage = boom\n"
        "import importlib, subagent.mcp_server, subagent.cli\n"
        "importlib.reload(subagent.mcp_server)\n"
        "assert ls._gemini_usage_cache is None\n"
    )
    done = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=60)
    assert done.returncode == 0, done.stderr


def test_snapshot_and_lane_listing_never_read_the_quota(tmp_path, monkeypatch):
    agy = Agy(LOW_WEEKLY)
    settings, store = _setup(tmp_path, monkeypatch, agy)
    snap = store.snapshot(settings)
    assert agy.calls == 0 and snap["gemini"]["state"] != "closed"


# ---- a closed gemini lane gets no dispatch ---------------------------------------------------------------------------


def test_a_closed_gemini_lane_gets_zero_dispatches(tmp_path, monkeypatch):
    settings, store = _setup(tmp_path, monkeypatch, Agy(LOW_WEEKLY), antigravity=("gemini",),
                             others=False)
    _refresh(settings, store)
    assert LaneState(settings.session_root).closed("gemini") is not None
    reg = Registry(settings, start_reaper=False)
    try:
        agent = reg.create_agent("t", tmp_path, provider="gemini", fallback="none")
        run = _wait(agent.delegate("do it", "true"))
    finally:
        reg.shutdown()
    assert run.state == FAILED
    assert [(h["lane"], h["outcome"]) for h in run.hops] == [("gemini", "skipped_closed")]
    assert not (tmp_path / "agy.ran").exists()


def test_dispatch_skips_an_antigravity_lane_closed_in_lane_state(tmp_path, monkeypatch):
    """The existing mechanism (Registry._route reads LaneState) already refuses a closed lane; pinned here for the antigravity driver."""
    settings, _ = _setup(tmp_path, monkeypatch, Agy(HEALTHY), antigravity=("gemini",), others=False)
    LaneState(settings.session_root).close(
        "gemini", datetime.now().astimezone() + timedelta(hours=1), "gemini_quota", "stop")
    reg = Registry(settings, start_reaper=False)
    try:
        agent = reg.create_agent("t", tmp_path, provider="gemini", fallback="none")
        run = _wait(agent.delegate("do it", "true"))
    finally:
        reg.shutdown()
    assert run.state == FAILED
    assert [(h["lane"], h["outcome"]) for h in run.hops] == [("gemini", "skipped_closed")]
    assert not (tmp_path / "agy.ran").exists()
