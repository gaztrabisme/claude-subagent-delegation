"""`lanes --json`, `list` and the stale-lane probe treat a lane whose driver is refused here as closed (RR-17). Spec: SPEC.md."""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

from subagent import cli, config, lane_status
from subagent.lane_status import FILENAME, LaneStatusStore, probe_stale_lanes
from tests.conftest import make_settings


def _bin(tmp_path: Path, name: str) -> str:
    d = tmp_path / "bin"
    d.mkdir(exist_ok=True)
    p = d / name
    p.write_text(f"#!{sys.executable}\nimport sys\nsys.exit(0)\n", encoding="utf-8")
    p.chmod(0o755)
    return str(p)


def _providers(tmp_path: Path, local: bool = False) -> dict:
    c = {"driver": "claude", "vendor": "zai", "base_url": "http://127.0.0.1:1", "api_key": "k",
         "binary": _bin(tmp_path, "claude")}
    if local:
        c["local"] = True
        c["health"] = {"kind": "omlx", "url": "http://127.0.0.1:1/api/status"}
    return {"c": c, "g": {"driver": "grok", "binary": _bin(tmp_path, "grok")}}  # grok has no hook guard: never refused


class Probes:
    """prompt_turn stub that records the lanes it is asked to probe."""

    def __init__(self):
        self.prompted: list[str] = []

    def __call__(self, settings, cfg, **kw):
        self.prompted.append(cfg.name)
        return {"ok": True, "output_tokens": 1, "ttft_seconds": 0.1, "wall_seconds": 0.1}


@pytest.fixture
def no_network(monkeypatch):
    def boom(*a, **k):
        raise AssertionError("a probe touched the network")
    monkeypatch.setattr(lane_status.health, "_http_get", boom)


def _store_settings(tmp_path):
    settings = make_settings(tmp_path, providers=_providers(tmp_path))
    return settings, LaneStatusStore(settings.session_root)


# ---- read time: the snapshot (used by `lanes`, `lanes --json` and the MCP `list` tool) ---------------------------------


@pytest.mark.parametrize("plat", ["linux", "win32"])
def test_snapshot_reports_a_refused_lane_closed_with_the_rr17_reason(tmp_path, monkeypatch, plat):
    settings, store = _store_settings(tmp_path)
    monkeypatch.setattr(sys, "platform", plat)
    view = store.snapshot(settings)["c"]
    assert view["state"] == "closed", view
    assert "RR-17" in (view["reason"] or "") and plat in view["reason"], view["reason"]


def test_snapshot_leaves_a_lane_that_is_not_refused_alone(tmp_path, monkeypatch):
    settings, store = _store_settings(tmp_path)
    monkeypatch.setattr(sys, "platform", "linux")
    view = store.snapshot(settings)["g"]
    assert view["state"] != "closed" and "RR-17" not in (view["reason"] or ""), view


def test_on_darwin_nothing_changes(tmp_path, monkeypatch):
    settings, store = _store_settings(tmp_path)
    monkeypatch.setattr(sys, "platform", "darwin")
    for view in store.snapshot(settings).values():
        assert view["state"] != "closed" and "RR-17" not in (view["reason"] or ""), view


def test_the_lanes_command_prints_the_refused_lane_closed(tmp_path, monkeypatch, capsys):
    settings, _store = _store_settings(tmp_path)
    monkeypatch.setattr(cli, "_prompt_turn", lambda *a, **k: pytest.fail("lanes --json must not probe"))
    monkeypatch.setattr(config, "load", lambda **kw: settings)
    monkeypatch.setattr(sys, "platform", "linux")
    assert cli.main(["lanes", "--json"]) == 0
    view = json.loads(capsys.readouterr().out)["c"]
    assert view["state"] == "closed" and "RR-17" in (view["reason"] or ""), view


# ---- the background probe skips it ----------------------------------------------------------------------------------


def test_the_stale_lane_probe_does_not_prompt_a_refused_lane(tmp_path, monkeypatch, no_network):
    settings, store = _store_settings(tmp_path)
    probes = Probes()
    monkeypatch.setattr(sys, "platform", "linux")
    probe_stale_lanes(settings, store, probes)
    assert "c" not in probes.prompted, "the stale-lane probe prompted a refused lane"
    assert probes.prompted == ["g"], "the lane that is not refused must still be probed"


def test_the_stale_lane_probe_does_not_check_a_refused_local_lane(tmp_path, monkeypatch, no_network):
    settings = make_settings(tmp_path, providers=_providers(tmp_path, local=True))
    store = LaneStatusStore(settings.session_root)
    calls: list[str] = []
    monkeypatch.setattr(lane_status, "_probe_local", lambda cfg, store, name, **kw: calls.append(name))
    monkeypatch.setattr(sys, "platform", "linux")
    probe_stale_lanes(settings, store, Probes())
    assert "c" not in calls, "the stale-lane probe health-checked a refused local lane"


def test_on_darwin_the_same_lane_is_probed(tmp_path, monkeypatch, no_network):
    settings, store = _store_settings(tmp_path)
    probes = Probes()
    monkeypatch.setattr(sys, "platform", "darwin")
    probe_stale_lanes(settings, store, probes)
    assert sorted(probes.prompted) == ["c", "g"]


# ---- the stored file is not rewritten: the refusal is computed at read time -------------------------------------------


def test_the_stored_status_is_not_changed_and_the_lane_reopens_on_darwin(tmp_path, monkeypatch, no_network):
    settings, store = _store_settings(tmp_path)
    monkeypatch.setattr(sys, "platform", "darwin")
    store.record_probe("c", True, detail=None)
    stored = json.loads((Path(settings.session_root) / FILENAME).read_text())["c"]
    monkeypatch.setattr(sys, "platform", "linux")
    assert store.snapshot(settings)["c"]["state"] == "closed"
    probe_stale_lanes(settings, store, Probes())
    after = json.loads((Path(settings.session_root) / FILENAME).read_text())["c"]
    assert after == stored, "reading or probing on a refusing platform rewrote the lane's stored record"
    assert "RR-17" not in json.dumps(after)
    monkeypatch.setattr(sys, "platform", "darwin")
    view = store.snapshot(settings)["c"]
    assert view["state"] == "open" and "RR-17" not in (view["reason"] or ""), view
