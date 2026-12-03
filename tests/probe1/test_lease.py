"""Several servers on one machine never probe the same lane in the same window (probe_lease)."""

from __future__ import annotations

import multiprocessing
import os
import time
from pathlib import Path

from subagent import config
from subagent.lane_status import LaneStatusStore, probe_stale_lanes

from .conftest import lane_settings, records


def worker(cfg_path: str, log_path: str, barrier, hold: float) -> None:
    settings = config.load(extra=Path(cfg_path))
    store = LaneStatusStore(settings.session_root)

    def prompt(_settings, cfg):
        with open(log_path, "a") as handle:
            handle.write(f"{os.getpid()}:{cfg.name}\n")
        time.sleep(hold)
        return {"ok": True, "state": "completed", "error": None, "input_tokens": 4,
                "output_tokens": 1, "cost": {"provider_usd": 0.001}}

    barrier.wait(timeout=20)
    probe_stale_lanes(settings, store, prompt)


def run_workers(tmp_path, settings, count, hold=0.4):
    ctx = multiprocessing.get_context("spawn")
    barrier = ctx.Barrier(count)
    log = tmp_path / "calls.log"
    procs = [ctx.Process(target=worker,
                         args=(str(tmp_path / "subagent.toml"), str(log), barrier, hold))
             for _ in range(count)]
    for proc in procs:
        proc.start()
    for proc in procs:
        proc.join(timeout=60)
        assert proc.exitcode == 0, proc.exitcode
    return log.read_text().splitlines() if log.exists() else []


def test_three_servers_probe_a_stale_lane_once_and_trace_it_once(tmp_path):
    settings = lane_settings(tmp_path)
    calls = run_workers(tmp_path, settings, 3)
    assert len(calls) == 1, calls
    probes = records(settings, "probe")
    assert len(probes) == 1 and probes[0]["outcome"] == "ok" and probes[0]["lane"] == "glm"


def test_each_lane_is_probed_once_across_servers(tmp_path):
    settings = lane_settings(tmp_path, ("glm", "glm-2"))
    calls = run_workers(tmp_path, settings, 3, hold=0.2)
    assert sorted(c.split(":")[1] for c in calls) == ["glm", "glm-2"]
    assert sorted(r["lane"] for r in records(settings, "probe")) == ["glm", "glm-2"]


def test_a_server_that_finds_the_lease_held_neither_prompts_nor_traces(tmp_path):
    settings = lane_settings(tmp_path)
    store = LaneStatusStore(settings.session_root)
    with store.probe_lease("glm") as leased:
        assert leased is True
        calls = run_workers(tmp_path, settings, 1, hold=0.0)
    assert calls == []
    assert records(settings, "probe") == []
    # Once released, the lane is still stale and the next server probes it.
    assert len(run_workers(tmp_path, settings, 1, hold=0.0)) == 1
    assert len(records(settings, "probe")) == 1
