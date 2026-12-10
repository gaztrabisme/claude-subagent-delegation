"""AWAIT-DONE-FIX 1: every cancelled run, started or not, gets exactly one done file."""

from __future__ import annotations

import json
import threading
import time

from ..await_done._support import read_done


def _wait_file(h, run_id, seconds=6):
    path = h.done_path(run_id)
    deadline = time.monotonic() + seconds
    while not path.exists() and time.monotonic() < deadline:
        time.sleep(0.05)
    return path


def _only_run_files(h, run_ids):
    names = sorted(p.name for p in h.done_dir.iterdir())
    assert names == sorted(f"{r}.json" for r in run_ids), names


def test_cancel_before_second_run_starts_writes_its_done_file(harness, tmp_path):
    harness.gate = threading.Event()
    first = harness.delegate(tmp_path, wait_seconds=0)
    second = harness.cont(first["agent_id"], "more", wait_seconds=0)
    assert second["run_id"] != first["run_id"]
    harness.cancel(first["agent_id"])
    for run_id in (first["run_id"], second["run_id"]):
        path = _wait_file(harness, run_id)
        assert path.exists(), f"no completion file for cancelled run {run_id}"
        assert read_done(harness, run_id)["state"] == "cancelled"
    _only_run_files(harness, [first["run_id"], second["run_id"]])


def test_cancel_while_working_writes_exactly_one_done_file(harness, tmp_path):
    harness.gate = threading.Event()
    out = harness.delegate(tmp_path, wait_seconds=0)
    time.sleep(0.3)
    harness.cancel(out["agent_id"])
    path = _wait_file(harness, out["run_id"])
    assert path.exists()
    assert json.loads(path.read_text(encoding="utf-8"))["state"] == "cancelled"
    time.sleep(0.5)
    _only_run_files(harness, [out["run_id"]])


def test_agent_close_on_a_non_final_run_writes_its_done_file(harness, tmp_path):
    harness.gate = threading.Event()
    first = harness.delegate(tmp_path, wait_seconds=0)
    second = harness.cont(first["agent_id"], "more", wait_seconds=0)
    harness.registry.agent(first["agent_id"]).close()
    for run_id in (first["run_id"], second["run_id"]):
        path = _wait_file(harness, run_id)
        assert path.exists(), f"Agent.close left no completion file for {run_id}"
        assert read_done(harness, run_id)["state"] == "cancelled"
