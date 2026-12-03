"""Every probe is traced (S170 to S174; FINISH-LINE check 8)."""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from subagent.lane_status import probe_stale_lanes
from subagent.telemetry.trace import Trace

from .conftest import Prompter, lane_settings, records, store_for

SRC = Path(__file__).resolve().parents[2] / "src" / "subagent"


def test_a_prompt_probe_writes_one_probe_record(tmp_path):
    settings = lane_settings(tmp_path)
    prompter = Prompter()
    probe_stale_lanes(settings, store_for(settings), prompter)
    assert prompter.calls == ["glm"]
    (rec,) = records(settings, "probe")
    assert rec["lane"] == "glm"
    assert rec["mode"] == "prompt"
    assert rec["outcome"] == "ok"
    assert rec["tokens"] == 15
    assert rec["cost"] == {"provider_usd": 0.0021}
    assert rec["reason"] is None
    assert isinstance(rec["elapsed_seconds"], (int, float)) and rec["elapsed_seconds"] >= 0
    assert rec["schema"] == 3


def test_a_probe_without_usage_numbers_records_zero_tokens_and_null_cost(tmp_path):
    settings = lane_settings(tmp_path)
    probe_stale_lanes(settings, store_for(settings),
                      Prompter({"ok": True, "state": "completed", "error": None}))
    (rec,) = records(settings, "probe")
    assert rec["tokens"] == 0 and rec["cost"] is None and rec["outcome"] == "ok"


def test_a_failed_probe_is_traced_as_failed(tmp_path):
    settings = lane_settings(tmp_path)
    probe_stale_lanes(settings, store_for(settings),
                      Prompter({"ok": False, "state": "refused", "error": "zai_1308",
                                "output_tokens": 1}))
    (rec,) = records(settings, "probe")
    assert rec["outcome"] == "failed" and rec["tokens"] == 1
    assert "zai_1308" in (rec["reason"] or "")


def test_a_probe_that_raises_is_traced_as_error(tmp_path):
    settings = lane_settings(tmp_path)
    probe_stale_lanes(settings, store_for(settings), Prompter(RuntimeError("boom")))
    (rec,) = records(settings, "probe")
    assert rec["outcome"] == "error" and "boom" in (rec["reason"] or "")
    assert rec["tokens"] == 0 and rec["cost"] is None


def test_the_trace_never_holds_a_key_value(tmp_path, monkeypatch):
    monkeypatch.setenv("GLM_API_KEY", "sk-probe-secret-value-123")
    settings = lane_settings(tmp_path)
    probe_stale_lanes(settings, store_for(settings),
                      Prompter({"ok": False, "state": "refused",
                                "error": "bad key sk-probe-secret-value-123"}))
    assert "sk-probe-secret-value-123" not in Path(settings.trace).read_text()


def test_an_explicit_trace_receives_the_records(tmp_path):
    settings = lane_settings(tmp_path)
    other = tmp_path / "other-trace.jsonl"
    probe_stale_lanes(settings, store_for(settings), Prompter(), trace=Trace(other))
    assert "probe" in other.read_text()
    assert records(settings, "probe") == []


def test_no_probe_no_record(tmp_path):
    settings = lane_settings(tmp_path)
    store = store_for(settings)
    prompter = Prompter()
    probe_stale_lanes(settings, store, prompter)
    probe_stale_lanes(settings, store, prompter)  # the lane is fresh now: nothing to probe
    assert prompter.calls == ["glm"]
    assert len(records(settings, "probe")) == 1


def test_a_lane_that_is_never_auto_probed_leaves_no_record(tmp_path):
    settings = lane_settings(tmp_path, ("glm",))
    prompter = Prompter()
    probe_stale_lanes(settings, store_for(settings), prompter, live_by_lane={"glm": 1})
    assert prompter.calls == [] and records(settings, "probe") == []


def test_the_mcp_probe_loop_hands_its_trace_to_the_probe():
    text = (SRC / "mcp_server.py").read_text()
    start = text.index("def _lane_probe_loop")
    body = text[start:text.index("app = MCPServer", start)]
    assert re.search(r"probe_stale_lanes\([^)]*trace\s*=\s*registry\.trace", body, re.S)
    assert "trace=\"off\"" not in body


@pytest.mark.parametrize("module", ["cli.py"])
def test_the_prompt_turn_reports_what_the_trace_needs(module):
    text = (SRC / module).read_text()
    start = text.index("def _prompt_turn")
    body = text[start:text.index("def _doctor_row", start)]
    assert '"input_tokens"' in body and '"cost"' in body
