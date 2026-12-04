"""Pins: graph admission treats RR-17 and CG-1 refused drivers as closed lanes."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

from subagent.graph.admission import Admission, Workers
from subagent.graph.journal import Journal
from subagent.graph.ledger import Ledger
from subagent.graph.store import Store
from subagent.graph.worker import _lane_open_fn
from subagent.providers import base

from ..conftest import make_settings

pytestmark = pytest.mark.uncontained_refusal


def _bin(tmp_path: Path, name: str) -> str:
    d = tmp_path / "bin"
    d.mkdir(exist_ok=True)
    p = d / name
    p.write_text(f"#!{sys.executable}\nimport sys\nsys.exit(0)\n", encoding="utf-8")
    p.chmod(0o755)
    return str(p)


@pytest.fixture
def settings(tmp_path):
    providers = {
        "codex": {"driver": "codex", "binary": _bin(tmp_path, "codex")},
        "grok": {"driver": "grok", "binary": _bin(tmp_path, "grok")},
        "glm": {"driver": "claude", "vendor": "zai", "base_url": "http://127.0.0.1:1",
                "api_key": "k", "binary": _bin(tmp_path, "claude")},
    }
    return make_settings(tmp_path, providers=providers)


@pytest.fixture
def darwin(monkeypatch):
    monkeypatch.setattr(sys, "platform", "darwin")


def test_production_value_is_in_force():
    assert frozenset({"codex", "grok"}) == base.UNCONTAINED_REFUSED


@pytest.mark.parametrize("lane", ["codex", "grok"])
def test_codex_and_grok_lanes_are_not_open(settings, darwin, lane):
    assert _lane_open_fn(settings)(lane) is False


def test_claude_lane_stays_open(settings, darwin):
    assert _lane_open_fn(settings)("glm") is True


def test_claude_is_a_hook_guard_driver():
    assert "claude" in base.HOOK_GUARD_DRIVERS


def test_claude_lane_not_open_off_macos(settings, monkeypatch):
    monkeypatch.setattr(sys, "platform", "linux")
    assert _lane_open_fn(settings)("glm") is False


def test_codex_lane_not_open_off_macos_either(settings, monkeypatch):
    monkeypatch.setattr(sys, "platform", "linux")
    assert _lane_open_fn(settings)("codex") is False


class _Clock:
    def __init__(self):
        self.now = 1_000_000.0

    def __call__(self):
        return self.now


def _admission(tmp_path, settings):
    clock = _Clock()
    store = Store(tmp_path / "g.sqlite3")
    ledger = Ledger(store)
    journal = Journal(store)
    ledger.ensure_pool("default", 1000.0)
    adm = Admission(store, ledger, journal, caps={"codex": 1, "glm": 1},
                    lane_open=_lane_open_fn(settings), workers=Workers(store, clock=clock),
                    clock=clock, lane_closed_timeout_s=300.0)
    path = ledger.open_root(root_run_id="gar", pool="default", requested_usd=50.0,
                            graph_id="g", graph_hash="h").run_path
    return adm, clock, path


def _enq(adm, rid, lane, path):
    adm.enqueue(request_id=rid, attempt=1, lane=lane, priority=3, fairness_key=path,
                run_path=path, node_id=rid.rsplit("/", 1)[-1], reserve_usd=0.5, deps=[])


def test_admission_never_grants_a_codex_task(tmp_path, settings, darwin):
    adm, clock, path = _admission(tmp_path, settings)
    _enq(adm, "gar/c", "codex", path)
    res = adm.try_acquire("gar/c", 1)
    assert (res.status, res.reason) == ("queued", "lane_closed")
    clock.now += 301
    res = adm.try_acquire("gar/c", 1)
    assert (res.status, res.reason) == ("refused", "lane_closed_timeout")


def test_admission_grants_a_claude_task(tmp_path, settings, darwin):
    adm, _clock, path = _admission(tmp_path, settings)
    _enq(adm, "gar/g", "glm", path)
    assert adm.try_acquire("gar/g", 1).status == "granted"
