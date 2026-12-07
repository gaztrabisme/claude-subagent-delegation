"""CG-1 through the production graph path: codex and grok are refused before any child starts."""

from __future__ import annotations

import pytest

from subagent.providers import base

from ._helpers import (
    SRC_GRAPH,
    build,
    claude_provider,
    patch_spawns,
    request,
    run_task,
    stub_binary,
)

pytestmark = pytest.mark.uncontained_refusal  # the production refusal set, not the suite's emptied one

CONTAINER = "container lane"


def test_production_refusal_set_is_codex_and_grok():
    assert frozenset({"codex", "grok"}) == base.UNCONTAINED_REFUSED


@pytest.mark.parametrize("driver", ["codex", "grok"])
def test_registry_dispatcher_refuses_codex_and_grok_with_no_child(tmp_path, monkeypatch, driver):
    marker = tmp_path / f"{driver}-started"
    spawned = patch_spawns(monkeypatch)
    ws = tmp_path / "ws"
    ws.mkdir()
    _s, registry, dispatcher = build(
        tmp_path, {driver: {"driver": driver, "binary": stub_binary(tmp_path, driver, marker)}})
    try:
        outcome = run_task(dispatcher, request(ws, driver))
    finally:
        registry.shutdown()
    assert outcome.status in ("failed", "lane_refused"), outcome
    assert CONTAINER in (outcome.error or "") + outcome.result_text, outcome
    assert driver in (outcome.error or "")
    assert not marker.exists(), f"the {driver} CLI was started"
    assert spawned == []
    assert outcome.run_id is None  # no run was ever created for it


def test_a_claude_lane_in_the_same_setup_does_spawn(tmp_path, monkeypatch):
    """The control that makes the two refusals above meaningful: same wiring, an open driver, one spawn."""
    marker = tmp_path / "codex-started"
    spawned = patch_spawns(monkeypatch)
    ws = tmp_path / "ws"
    ws.mkdir()
    _s, registry, dispatcher = build(tmp_path, {
        "codex": {"driver": "codex", "binary": stub_binary(tmp_path, "codex", marker)},
        "glm": claude_provider("glm")})
    try:
        outcome = run_task(dispatcher, request(ws, "glm"))
    finally:
        registry.shutdown()
    assert outcome.status == "completed", outcome
    assert len(spawned) == 1 and not marker.exists()


def test_a_refusal_in_the_lane_table_is_not_overridden_by_the_graph_default_lane(tmp_path, monkeypatch):
    """The graph names its lane per task and never falls back (fallback='none'): a refused lane does
    not quietly run on the next provider."""
    spawned = patch_spawns(monkeypatch)
    marker = tmp_path / "codex-started"
    ws = tmp_path / "ws"
    ws.mkdir()
    _s, registry, dispatcher = build(tmp_path, {
        "codex": {"driver": "codex", "binary": stub_binary(tmp_path, "codex", marker)},
        "glm": claude_provider("glm")})
    try:
        outcome = run_task(dispatcher, request(ws, "codex"))
    finally:
        registry.shutdown()
    assert outcome.status in ("failed", "lane_refused")
    assert spawned == [] and not marker.exists()
    assert "fallback=\"none\"" in (SRC_GRAPH / "registry_dispatcher.py").read_text()
