"""G1t round 2 section 3: scripts/coord_meter.py reads amounts through `read_amount`."""

from __future__ import annotations

import datetime as dt
import importlib.util
import json
import subprocess
import sys
from pathlib import Path

import pytest

from subagent.amounts import read_amount

from ..g1t.helpers import BAD_IDS, BAD_VALUES, INF, NAN, ROOT

START = dt.datetime(2026, 11, 27, tzinfo=dt.UTC)
END = dt.datetime(2026, 11, 28, tzinfo=dt.UTC)
PRICING = {"models": {"m1": {"input": 2.0, "output": 10.0}}}


@pytest.fixture(scope="module")
def cm():
    spec = importlib.util.spec_from_file_location("g1t_r2_coord_meter", ROOT / "scripts" / "coord_meter.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _msg(i: int, ts: str, **usage) -> dict:
    return {"type": "assistant", "uuid": f"u{i}", "timestamp": ts,
            "message": {"id": f"m{i}", "model": "m1", "usage": usage}}


def _write(tmp_path: Path, records: list[dict]) -> Path:
    path = tmp_path / "projects"
    path.mkdir(exist_ok=True)
    (path / "s1.jsonl").write_text("\n".join(json.dumps(r) for r in records) + "\n", encoding="utf-8")
    return path


def _meter(cm, projects: Path, pricing=PRICING) -> dict:
    return cm.meter(projects, ["s1"], START, END, {}, pricing)


# ---- _num is read_amount ----------------------------------------------------------

BATTERY = [
    None, True, False, 0, 1, 7, 1.5, -1, -0.5, -0.0, 0.0, NAN, INF, -INF, "1.5", " 2 ", "-3",
    "null", "NULL", "unknown", "", "  ", "abc", "nan", "inf", "1e999", [], {}, (1,), 10**400,
    -(10**400), 10**20, 1e308, "0x10", b"1",
]


@pytest.mark.parametrize("value", BATTERY, ids=repr)
def test_num_agrees_with_read_amount(cm, value):
    assert cm._num(value) == read_amount(value)


def test_num_rejects_each_bad_amount(cm):
    for bad in BAD_VALUES:
        assert cm._num(bad) is None, bad


def test_guard_num_keeps_valid_values(cm):
    assert cm._num(2) == 2.0
    assert cm._num("0.5") == 0.5
    assert cm._num(0) == 0.0


@pytest.mark.parametrize("bad", [NAN, INF, -INF, -1, True, "abc", "nan", 10**400, "null"], ids=repr)
@pytest.mark.parametrize("which", ["input", "output"])
def test_a_rejected_model_rate_leaves_the_model_unpriced(cm, tmp_path, bad, which):
    projects = _write(tmp_path, [_msg(1, "2026-11-27T10:00:00Z", input_tokens=1000, output_tokens=100)])
    rate = {"input": 2.0, "output": 10.0, which: bad}
    out = _meter(cm, projects, {"models": {"m1": rate}})
    block = out["roles"]["coordinator"]
    assert block["models"]["m1"]["usd"] is None
    assert block["unpriced_models"] == ["m1"]


# ---- sums are unknown on a rejected part ------------------------------------------

TOKEN_FIELDS = ["input_tokens", "output_tokens", "cache_read_input_tokens", "cache_creation_input_tokens"]


@pytest.mark.parametrize("bad", BAD_VALUES, ids=BAD_IDS)
@pytest.mark.parametrize("field", TOKEN_FIELDS)
def test_a_rejected_token_part_makes_the_token_sums_unknown(cm, tmp_path, bad, field):
    good = _msg(1, "2026-11-27T10:00:00Z", input_tokens=1000, output_tokens=500)
    broken = _msg(2, "2026-11-27T10:01:00Z", **{"input_tokens": 10, field: bad})
    out = _meter(cm, _write(tmp_path, [good, broken]))
    block = out["roles"]["coordinator"]
    assert block["tokens"]["total"] is None
    assert out["total"]["tokens"]["total"] is None
    assert block["usd"] is None


def test_guard_absent_or_none_token_parts_count_zero(cm, tmp_path):
    recs = [_msg(1, "2026-11-27T10:00:00Z", input_tokens=10),
            _msg(2, "2026-11-27T10:01:00Z", input_tokens=5, output_tokens=None)]
    out = _meter(cm, _write(tmp_path, recs))
    assert out["roles"]["coordinator"]["tokens"]["input"] == 15
    assert out["roles"]["coordinator"]["tokens"]["total"] == 15


def _approx(a, b, path="") -> None:
    if isinstance(b, float):
        assert a == pytest.approx(b, rel=1e-12), path
    elif isinstance(b, dict):
        assert isinstance(a, dict) and set(a) == set(b), path
        for key in b:
            _approx(a[key], b[key], f"{path}/{key}")
    elif isinstance(b, list):
        assert isinstance(a, list) and len(a) == len(b), path
        for i, (x, y) in enumerate(zip(a, b, strict=True)):
            _approx(x, y, f"{path}[{i}]")
    else:
        assert a == b and type(a) is type(b), path


PINNED = {
    "window": {"start": "2026-11-27T00:00:00Z", "end": "2026-11-28T00:00:00Z"},
    "sessions": ["s1"],
    "roles": {
        "coordinator": {
            "records": 2, "messages": 2,
            "models": {"m1": {"input": 4000, "cache_write": 400, "cache_read": 2000, "output": 600,
                              "total": 7000, "messages": 2, "usd": 0.0154}},
            "tokens": {"input": 4000, "cache_write": 400, "cache_read": 2000, "output": 600,
                       "total": 7000},
            "usd": 0.0154, "unpriced_models": [], "wall_minutes": 2.0, "active_minutes": 2.0,
            "human_messages": 0, "share_of_claude_tokens": 1.0,
        }
    },
    "total": {"tokens": {"input": 4000, "cache_write": 400, "cache_read": 2000, "output": 600,
                         "total": 7000},
              "usd": 0.0154, "unpriced_models": [], "messages": 2},
}


def _pinned_projects(tmp_path: Path) -> Path:
    return _write(tmp_path, [
        _msg(1, "2026-11-27T10:00:00Z", input_tokens=1000, output_tokens=500,
             cache_read_input_tokens=2000, cache_creation_input_tokens=400),
        _msg(2, "2026-11-27T10:02:00Z", input_tokens=3000, output_tokens=100),
    ])


def test_guard_output_for_a_valid_fixture_is_unchanged(cm, tmp_path):
    out = json.loads(json.dumps(_meter(cm, _pinned_projects(tmp_path))))
    _approx(out, PINNED)


def test_guard_cli_output_for_a_valid_fixture_is_unchanged(tmp_path):
    projects = _pinned_projects(tmp_path)
    pricing = tmp_path / "pricing.toml"
    pricing.write_text('[models.m1]\ninput = 2.0\noutput = 10.0\n', encoding="utf-8")
    proc = subprocess.run(
        [sys.executable, str(ROOT / "scripts" / "coord_meter.py"), "--projects-dir", str(projects),
         "--session", "s1", "--start", "2026-11-27T00:00:00Z", "--end", "2026-11-28T00:00:00Z",
         "--pricing", str(pricing)],
        capture_output=True, text=True, cwd=tmp_path, timeout=60, check=False,
    )
    assert proc.returncode == 0, proc.stderr
    _approx(json.loads(proc.stdout), PINNED)
