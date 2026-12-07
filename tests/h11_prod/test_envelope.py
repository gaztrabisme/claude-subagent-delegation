"""The usage-envelope check through RegistryDispatcher: over the line is lane_refused with no child."""

from __future__ import annotations

from ._helpers import DRIVER_LANES, seed_percent

PLAN_ROWS = "\n".join(f"| {lane} | measured | at most 4 runs a week | 15% of the window |"
                      for lane in DRIVER_LANES.values())
ALL_LANES_PLAN = f"""# Lane plan

## Usage envelopes

| Lane | Measured so far | Envelope | Reserve (never planned) |
|---|---|---|---|
{PLAN_ROWS}

## Other
text
"""


def test_over_the_envelope_is_lane_refused_and_nothing_is_spawned(make_rig, driver):
    rig = make_rig(driver, plan=ALL_LANES_PLAN)
    seed_percent(rig.settings, rig.lane, 93.0)  # reserve 15% of the window: the line is 85% used
    outcome = rig.run()
    assert outcome.status == "lane_refused", outcome
    assert rig.spawns() == []
    hops = [r for r in _trace(rig) if r["kind"] == "hop"]
    assert hops and hops[0]["code"] == "envelope" and hops[0]["outcome"] == "refused", hops


def test_just_under_the_envelope_runs_and_spawns_exactly_one_child(make_rig, driver):
    rig = make_rig(driver, plan=ALL_LANES_PLAN)
    seed_percent(rig.settings, rig.lane, 84.9)
    outcome = rig.run()
    assert outcome.status == "completed", outcome
    assert len(rig.spawns()) == 1
    assert not [r for r in _trace(rig) if r["kind"].startswith("envelope_")]


def _trace(rig):
    import json

    path = rig.tmp_path / "trace.jsonl"
    return [json.loads(line) for line in path.read_text().splitlines() if line.strip()]
