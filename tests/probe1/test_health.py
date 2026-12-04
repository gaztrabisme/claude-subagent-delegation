"""A health-only probe is free, never envelope-refused, and still traced."""

from __future__ import annotations

import json

from subagent.lane_status import probe_stale_lanes

from .conftest import Prompter, omlx_settings, plan_file, records, runs_today, seed_runs, store_for

OK = (200, json.dumps({"status": "ok", "models_loaded": 1, "loaded_models": ["m"]}).encode())


def patch_http(monkeypatch, answer):
    calls: list[str] = []

    def get(url, headers=None, timeout=None):
        calls.append(url)
        return answer

    monkeypatch.setattr("subagent.health._http_get", get)
    return calls


def test_a_health_probe_is_traced_with_no_tokens_and_no_cost(tmp_path, monkeypatch):
    settings = omlx_settings(tmp_path, monkeypatch)
    calls = patch_http(monkeypatch, OK)
    prompter = Prompter()
    probe_stale_lanes(settings, store_for(settings), prompter)
    assert len(calls) == 1 and prompter.calls == [], "a local lane is never prompted"
    (rec,) = records(settings, "probe")
    assert rec["lane"] == "omlx" and rec["mode"] == "health" and rec["outcome"] == "ok"
    assert rec["tokens"] == 0
    assert rec["cost"] is None or rec["cost"] == {"provider_usd": 0.0}


def test_a_failed_health_probe_is_traced_as_failed(tmp_path, monkeypatch):
    settings = omlx_settings(tmp_path, monkeypatch)
    patch_http(monkeypatch, None)
    probe_stale_lanes(settings, store_for(settings), Prompter())
    (rec,) = records(settings, "probe")
    assert rec["mode"] == "health" and rec["outcome"] == "failed"
    assert "answer" in (rec["reason"] or "")


def test_a_health_probe_is_free_even_when_the_envelope_is_spent(tmp_path, monkeypatch):
    settings = omlx_settings(tmp_path, monkeypatch,
                             plan=plan_file(tmp_path, omlx="at most 1 runs a day"))
    seed_runs(settings, "omlx", 1)
    calls = patch_http(monkeypatch, OK)
    probe_stale_lanes(settings, store_for(settings), Prompter())
    assert len(calls) == 1
    assert [r["outcome"] for r in records(settings, "probe")] == ["ok"]


def test_a_health_probe_does_not_use_up_the_envelope(tmp_path, monkeypatch):
    settings = omlx_settings(tmp_path, monkeypatch,
                             plan=plan_file(tmp_path, omlx="at most 1 runs a day"))
    patch_http(monkeypatch, OK)
    probe_stale_lanes(settings, store_for(settings), Prompter())
    assert len(records(settings, "probe")) == 1
    assert runs_today(settings, "omlx") == 0
