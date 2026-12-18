"""AWAIT-DONE: the completion file written once per run at <session_root>/done/<run_id>.json."""

from __future__ import annotations

import json
import os
import threading
import time
from pathlib import Path

import pytest

from subagent.telemetry import trace as trace_module

from ..test_runs import _result
from ._support import SECRET, harness, read_done  # noqa: F401 - fixture


def _timeout_run(h, tmp_path):
    h.gate = threading.Event()
    return h.delegate(tmp_path, timeout=1, wait_seconds=40)


def _cancelled_run(h, tmp_path):
    h.gate = threading.Event()
    out = h.delegate(tmp_path, wait_seconds=0)
    time.sleep(0.3)
    h.cancel(out["agent_id"])
    return h.await_run(out["run_id"], wait_seconds=10)


def _failed_run(h, tmp_path):
    h.events = lambda: [
        {"type": "system", "subtype": "init", "session_id": "s"},
        {"type": "result", "subtype": "error_during_execution", "is_error": True,
         "result": "boom", "session_id": "s", "usage": {}},
    ]
    return h.delegate(tmp_path, fallback="none")


SCENARIOS = {
    "completed": (lambda h, p: h.delegate(p), lambda out: out["state"] == "completed"),
    "completed_unverified": (lambda h, p: h.delegate(p, verification="test -s no-such-file"),
                             lambda out: out["state"] == "completed_unverified"),
    "failed": (_failed_run, lambda out: out["state"] == "failed"),
    "timeout": (_timeout_run,
                lambda out: out["state"] == "failed" and out.get("finish_reason") == "timeout"),
    "cancelled": (_cancelled_run, lambda out: out["state"] == "cancelled"),
}


@pytest.mark.parametrize("name", list(SCENARIOS))
def test_file_appears_for_each_final_state(harness, tmp_path, name):
    drive, reached = SCENARIOS[name]
    out = drive(harness, tmp_path)
    assert reached(out), f"scenario {name} did not reach its state: {out.get('state')}"
    path = harness.done_path(out["run_id"])
    deadline = time.monotonic() + 5
    while not path.exists() and time.monotonic() < deadline:
        time.sleep(0.05)
    assert path.exists(), f"no completion file at {path}"
    view = read_done(harness, out["run_id"])
    assert view["state"] == out["state"]
    assert view["run_id"] == out["run_id"]


def test_content_equals_the_await_view(harness, tmp_path):
    out = harness.delegate(tmp_path)
    view = read_done(harness, out["run_id"])
    again = harness.await_run(out["run_id"])
    for key in ("run_id", "agent_id", "state", "finish_reason", "usage", "verification",
                "result", "error"):
        assert view.get(key) == again.get(key), key
    assert view["state"] == "completed"
    assert view["verification"] is not None


def test_no_secret_in_the_file(harness, tmp_path):
    harness.events = lambda: _result(f"the key is {SECRET} ok")
    out = harness.delegate(tmp_path)
    assert out["state"] == "completed"
    text = harness.done_path(out["run_id"]).read_text(encoding="utf-8")
    assert SECRET not in text
    assert "result" in json.loads(text)


def test_done_file_in_responses(harness, tmp_path):
    out = harness.delegate(tmp_path)
    expected = str(harness.done_path(out["run_id"]))
    assert out["done_file"] == expected
    assert os.path.isabs(out["done_file"])
    assert harness.await_run(out["run_id"])["done_file"] == expected
    follow = harness.cont(out["agent_id"], "more")
    assert follow["done_file"] == str(harness.done_path(follow["run_id"]))
    assert follow["run_id"] != out["run_id"]


def test_done_file_named_while_run_is_still_going(harness, tmp_path):
    harness.gate = threading.Event()
    out = harness.delegate(tmp_path, wait_seconds=0)
    assert out["state"] not in ("completed", "failed", "cancelled")
    assert out["done_file"] == str(harness.done_path(out["run_id"]))
    assert not Path(out["done_file"]).exists()


def test_atomic_write_and_exactly_once(harness, tmp_path, monkeypatch):
    replaced: list[tuple[str, str]] = []
    real = os.replace

    def spy(src, dst, *a, **k):
        replaced.append((str(src), str(dst)))
        return real(src, dst, *a, **k)

    monkeypatch.setattr(os, "replace", spy)
    harness.gate = threading.Event()
    out = harness.delegate(tmp_path, wait_seconds=0)
    final = harness.done_path(out["run_id"])
    seen_partial: list[str] = []
    seen_ok = threading.Event()
    stop = threading.Event()

    def watch():
        while not stop.is_set():
            try:
                raw = final.read_bytes()
            except FileNotFoundError:
                continue
            try:
                json.loads(raw)
                seen_ok.set()
            except ValueError:
                seen_partial.append(raw[:40].decode("utf-8", "replace"))

    t = threading.Thread(target=watch, daemon=True)
    t.start()
    time.sleep(0.2)
    harness.gate.set()
    assert seen_ok.wait(10), "completion file never appeared"
    harness.await_run(out["run_id"])
    harness.await_run(out["run_id"])
    time.sleep(0.3)
    stop.set()
    t.join(2)
    assert seen_partial == []
    to_final = [(s, d) for s, d in replaced if d == str(final)]
    assert len(to_final) == 1, replaced
    assert to_final[0][0] != str(final)
    assert [p.name for p in harness.done_dir.iterdir()] == [final.name]


def test_written_after_the_trace_record(harness, tmp_path, monkeypatch):
    order: list[str] = []
    real_write = trace_module.Trace.write

    def write(self, kind, **fields):
        if kind == "run":
            order.append("trace")
        return real_write(self, kind, **fields)

    real_replace = os.replace

    def replace(src, dst, *a, **k):
        if str(dst).endswith(".json") and os.sep + "done" + os.sep in str(dst):
            order.append("done")
        return real_replace(src, dst, *a, **k)

    monkeypatch.setattr(trace_module.Trace, "write", write)
    monkeypatch.setattr(os, "replace", replace)
    out = harness.delegate(tmp_path)
    assert harness.done_path(out["run_id"]).exists()
    assert order == ["trace", "done"]
