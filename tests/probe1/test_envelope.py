"""Probe usage counts against the envelope, and a refused probe is not sent."""

from __future__ import annotations

from subagent.lane_status import probe_stale_lanes

from .conftest import (
    Prompter,
    lane_settings,
    plan_file,
    records,
    runs_today,
    seed_runs,
    store_for,
)


def test_a_probe_counts_as_a_run_for_the_lane(tmp_path):
    settings = lane_settings(tmp_path, plan=plan_file(tmp_path))
    assert runs_today(settings, "glm") == 0
    probe_stale_lanes(settings, store_for(settings), Prompter())
    assert runs_today(settings, "glm") == 1


def test_a_probe_cost_counts_toward_the_month(tmp_path):
    settings = lane_settings(tmp_path, plan=plan_file(tmp_path))
    probe_stale_lanes(settings, store_for(settings),
                      Prompter({"ok": True, "state": "completed", "error": None,
                                "output_tokens": 2, "cost": {"provider_usd": 0.5}}))
    snap = store_for(settings).snapshot(settings, count_runs=True)
    assert snap["glm"]["spend"]["month_usd"] == 0.5


def test_a_probe_the_envelope_would_refuse_is_not_sent(tmp_path):
    settings = lane_settings(tmp_path, plan=plan_file(tmp_path, glm="at most 2 runs a day"))
    seed_runs(settings, "glm", 2)
    prompter = Prompter()
    probe_stale_lanes(settings, store_for(settings), prompter)
    assert prompter.calls == []
    (rec,) = records(settings, "probe")
    assert rec["outcome"] == "refused" and rec["mode"] == "prompt"
    assert "envelope" in (rec["reason"] or "")
    assert rec["tokens"] == 0 and rec["cost"] is None
    assert runs_today(settings, "glm") == 2, "a refused probe must not use up the envelope"


def test_a_closed_lane_is_never_probed(tmp_path):
    settings = lane_settings(tmp_path, plan=plan_file(tmp_path, glm="0"))
    prompter = Prompter()
    probe_stale_lanes(settings, store_for(settings), prompter)
    assert prompter.calls == []
    assert [r["outcome"] for r in records(settings, "probe")] == ["refused"]


def test_one_envelope_is_shared_by_a_lane_family_within_one_pass(tmp_path):
    # glm and glm-2 share the row for "glm": one run left, so only the first probe is sent.
    settings = lane_settings(tmp_path, ("glm", "glm-2"),
                             plan=plan_file(tmp_path, glm="at most 2 runs a day"))
    seed_runs(settings, "glm", 1)
    prompter = Prompter()
    probe_stale_lanes(settings, store_for(settings), prompter)
    assert prompter.calls == ["glm"]
    assert sorted(r["outcome"] for r in records(settings, "probe")) == ["ok", "refused"]
    assert [r["lane"] for r in records(settings, "probe") if r["outcome"] == "refused"] \
        == ["glm-2"]


def test_with_no_plan_configured_probes_are_not_limited_but_still_traced(tmp_path):
    settings = lane_settings(tmp_path)
    seed_runs(settings, "glm", 50)
    prompter = Prompter()
    probe_stale_lanes(settings, store_for(settings), prompter)
    assert prompter.calls == ["glm"]
    assert [r["outcome"] for r in records(settings, "probe")] == ["ok"]


def test_a_lane_below_its_limit_is_probed(tmp_path):
    settings = lane_settings(tmp_path, plan=plan_file(tmp_path, glm="at most 2 runs a day"))
    seed_runs(settings, "glm", 1)
    prompter = Prompter()
    probe_stale_lanes(settings, store_for(settings), prompter)
    assert prompter.calls == ["glm"]
