"""Pins GW-USAGE r2 (SPEC.md): a Gemini stop reading only extends closures, never erases harness_unverified."""
from __future__ import annotations

import ast
import inspect
import json
import threading
from datetime import datetime, timedelta

import pytest

from subagent import lane_state, lane_status
from subagent.lane_state import LaneState
from subagent.lane_status import LaneStatusStore, probe_stale_lanes

from ..conftest import make_settings

HU = "harness_unverified"


def _now() -> datetime:
    return datetime.now().astimezone()


def _h(n: float) -> timedelta:
    return timedelta(hours=n)


def _raw(state: LaneState, lane: str, until: datetime, code: str, message: str = "seed") -> None:
    """Write an entry as-is, so past closed_until values can be seeded."""
    state.path.parent.mkdir(parents=True, exist_ok=True)
    state.path.write_text(json.dumps({lane: {
        "closed_until": until.isoformat(), "code": code, "message": message,
        "set_at": (_now() - _h(1)).isoformat(),
    }}), encoding="utf-8")


def _entry(state: LaneState, lane: str) -> dict | None:
    data = json.loads(state.path.read_text(encoding="utf-8")) if state.path.exists() else {}
    return data.get(lane)


# ---- LaneState.close_if_later, direct ------------------------------------------------------------


def test_no_entry_is_written_and_returns_true(tmp_path):
    s = LaneState(tmp_path)
    until = _now() + _h(2)
    assert s.close_if_later("gemini", until, "gemini_quota", "m") is True
    e = _entry(s, "gemini")
    assert e["code"] == "gemini_quota" and e["message"] == "m"
    assert datetime.fromisoformat(e["closed_until"]) == until


@pytest.mark.parametrize("delta", [-_h(1), timedelta(seconds=-1), timedelta(0)])
def test_a_stop_at_or_before_now_returns_false_and_writes_nothing(tmp_path, delta):
    s = LaneState(tmp_path)
    assert s.close_if_later("gemini", _now() + delta, "gemini_quota", "m") is False
    assert not s.path.exists() or _entry(s, "gemini") is None


def test_a_past_stop_does_not_overwrite_a_live_closure(tmp_path):  # (a)
    s = LaneState(tmp_path)
    s.close("gemini", _now() + _h(3), "other", "live")
    before = _entry(s, "gemini")
    assert s.close_if_later("gemini", _now() - _h(1), "gemini_quota", "stale") is False
    assert _entry(s, "gemini") == before


def test_a_shorter_stop_does_not_shorten_a_longer_live_closure(tmp_path):  # (b)
    s = LaneState(tmp_path)
    s.close("gemini", _now() + _h(5), "other", "long")
    before = _entry(s, "gemini")
    assert s.close_if_later("gemini", _now() + _h(1), "gemini_quota", "short") is False
    assert _entry(s, "gemini") == before


def test_an_equal_stop_does_not_rewrite_a_live_closure(tmp_path):  # (b)
    s = LaneState(tmp_path)
    until = _now() + _h(2)
    s.close("gemini", until, "other", "same")
    before = _entry(s, "gemini")
    assert s.close_if_later("gemini", until, "gemini_quota", "equal") is False
    assert _entry(s, "gemini") == before


@pytest.mark.parametrize("existing", [_h(1), _h(9), -_h(2)])
def test_a_harness_unverified_entry_is_never_replaced(tmp_path, existing):  # (c)
    s = LaneState(tmp_path)
    _raw(s, "gemini", _now() + existing, HU, "hold")
    before = _entry(s, "gemini")
    assert s.close_if_later("gemini", _now() + _h(20), "gemini_quota", "later") is False
    assert _entry(s, "gemini") == before


def test_a_later_stop_extends_a_shorter_live_closure(tmp_path):
    s = LaneState(tmp_path)
    s.close("gemini", _now() + _h(1), "other", "short")
    new = _now() + _h(4)
    assert s.close_if_later("gemini", new, "gemini_quota", "longer") is True
    e = _entry(s, "gemini")
    assert e["code"] == "gemini_quota" and e["message"] == "longer"
    assert datetime.fromisoformat(e["closed_until"]) == new


def test_an_expired_non_harness_entry_is_replaced(tmp_path):
    s = LaneState(tmp_path)
    _raw(s, "gemini", _now() - _h(2), "other", "old")
    new = _now() + _h(2)
    assert s.close_if_later("gemini", new, "gemini_quota", "fresh") is True
    e = _entry(s, "gemini")
    assert e["code"] == "gemini_quota" and datetime.fromisoformat(e["closed_until"]) == new


def test_other_lanes_are_untouched(tmp_path):
    s = LaneState(tmp_path)
    s.close("other-lane", _now() + _h(1), "x", "keep")
    before = _entry(s, "other-lane")
    s.close_if_later("gemini", _now() + _h(2), "gemini_quota", "m")
    assert _entry(s, "other-lane") == before


# ---- concurrency / locking ---------------------------------------------------------------------


def test_close_if_later_holds_the_lock_across_the_read_and_the_write(tmp_path, monkeypatch):
    s = LaneState(tmp_path)
    depth = {"n": 0}
    seen: list[tuple[str, int]] = []
    real_locked, real_load, real_write = s._locked, s._load, s._write

    import contextlib

    @contextlib.contextmanager
    def locked():
        with real_locked():
            depth["n"] += 1
            try:
                yield
            finally:
                depth["n"] -= 1

    def load():
        seen.append(("load", depth["n"]))
        return real_load()

    def write(data):
        seen.append(("write", depth["n"]))
        return real_write(data)

    monkeypatch.setattr(s, "_locked", locked)
    monkeypatch.setattr(s, "_load", load)
    monkeypatch.setattr(s, "_write", write)
    assert s.close_if_later("gemini", _now() + _h(2), "gemini_quota", "m") is True
    assert ("load", 1) in seen and ("write", 1) in seen
    assert all(d >= 1 for _, d in seen)


def test_a_harness_unverified_close_after_the_read_is_not_overwritten(tmp_path, monkeypatch):
    s = LaneState(tmp_path)
    real_load = s._load
    state = {"fired": False, "thread": None, "alive_inside": None}

    def racing_load():
        data = real_load()
        if not state["fired"]:
            state["fired"] = True
            t = threading.Thread(
                target=lambda: s.close("gemini", _now() + _h(1), HU, "hold"), daemon=True)
            state["thread"] = t
            t.start()
            t.join(0.3)
            state["alive_inside"] = t.is_alive()  # must be blocked on the lock we hold
        return data

    monkeypatch.setattr(s, "_load", racing_load)
    assert s.close_if_later("gemini", _now() + _h(6), "gemini_quota", "stop") is True
    state["thread"].join(5)
    assert state["alive_inside"] is True
    e = _entry(s, "gemini")
    assert e["code"] == HU  # the hold landed after, and survives


# ---- through probe_stale_lanes -----------------------------------------------------------------


def _providers():
    return {name: {"driver": "antigravity", "vendor": "gemini", "binary": "/bin/true",
                   "network_allow": ["generativelanguage.googleapis.com"]}
            for name in ("gemini", "gemini-neon")}


def _wire(tmp_path, monkeypatch, until: datetime):
    settings = make_settings(tmp_path, providers=_providers())
    monkeypatch.setattr(lane_status, "gemini_usage", lambda *a, **k: {"fake": True})
    monkeypatch.setattr(lane_status, "gemini_stop", lambda usage: {
        "closed_until": until.isoformat(), "reason": "fake stop"})
    store = LaneStatusStore(settings.session_root)

    def probe(settings, cfg, **kw):
        return {"ok": True, "output_tokens": 1, "ttft_seconds": 0.1, "wall_seconds": 0.1}

    def run():
        return probe_stale_lanes(settings, store, probe)

    return LaneState(settings.session_root), run


def test_wire_a_past_stop_does_not_reopen_a_live_closure(tmp_path, monkeypatch):  # (a)
    s, run = _wire(tmp_path, monkeypatch, _now() - _h(1))
    s.close("gemini", _now() + _h(3), "other", "live")
    before = _entry(s, "gemini")
    run()
    assert _entry(s, "gemini") == before
    assert s.closed("gemini") is not None


def test_wire_a_stop_at_now_does_not_reopen_a_live_closure(tmp_path, monkeypatch):  # (a)
    s, run = _wire(tmp_path, monkeypatch, _now())
    s.close("gemini", _now() + _h(3), "other", "live")
    before = _entry(s, "gemini")
    run()
    assert _entry(s, "gemini") == before


def test_wire_a_shorter_stop_does_not_shorten_a_longer_closure(tmp_path, monkeypatch):  # (b)
    s, run = _wire(tmp_path, monkeypatch, _now() + _h(1))
    s.close("gemini", _now() + _h(5), "other", "long")
    before = _entry(s, "gemini")
    run()
    assert _entry(s, "gemini") == before


@pytest.mark.parametrize("existing", [_h(1), _h(9), -_h(2)])
def test_wire_a_harness_unverified_entry_survives_a_stop(tmp_path, monkeypatch, existing):  # (c)
    s, run = _wire(tmp_path, monkeypatch, _now() + _h(20))
    _raw(s, "gemini", _now() + existing, HU, "hold")
    before = _entry(s, "gemini")
    run()
    assert _entry(s, "gemini") == before
    assert s.closed("gemini") is not None  # still closed, even when its time is past


def test_wire_a_later_stop_extends_a_shorter_closure(tmp_path, monkeypatch):
    new = _now() + _h(6)
    s, run = _wire(tmp_path, monkeypatch, new)
    s.close("gemini", _now() + _h(1), "other", "short")
    run()
    e = _entry(s, "gemini")
    assert e["code"] == lane_status.GEMINI_STOP_CODE
    assert abs(datetime.fromisoformat(e["closed_until"]) - new) < timedelta(seconds=1)


def test_wire_an_expired_entry_is_replaced_and_the_other_lane_is_closed(tmp_path, monkeypatch):
    new = _now() + _h(3)
    s, run = _wire(tmp_path, monkeypatch, new)
    _raw(s, "gemini", _now() - _h(2), "other", "old")
    run()
    assert _entry(s, "gemini")["code"] == lane_status.GEMINI_STOP_CODE
    assert _entry(s, "gemini-neon")["code"] == lane_status.GEMINI_STOP_CODE


# ---- static ------------------------------------------------------------------------------------


def test_the_closer_never_calls_close_and_uses_close_if_later():
    tree = ast.parse(inspect.getsource(lane_status._close_gemini_quota_lanes).lstrip())
    attrs = [n.func.attr for n in ast.walk(tree)
             if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute)]
    assert "close" not in attrs
    assert "close_if_later" in attrs
    assert hasattr(lane_state.LaneState, "close_if_later")
