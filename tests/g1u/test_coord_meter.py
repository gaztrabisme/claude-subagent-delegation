"""G1u spec 3: duplicate message records in scripts/coord_meter.py.

One message (same id, same file) can carry several records. If any of them has a rejected
usage count, the message's usage is unknown and so are its tokens, USD and every total that
includes it. If all are clean, the record kept is the current one: largest by size, then output.
"""

from __future__ import annotations

import datetime as dt
import importlib.util
import json
from pathlib import Path

import pytest

from ..g1t.helpers import BAD_IDS, BAD_VALUES, ROOT

START = dt.datetime(2026, 11, 27, tzinfo=dt.UTC)
END = dt.datetime(2026, 11, 28, tzinfo=dt.UTC)
PRICING = {"models": {"m1": {"input": 2.0, "output": 10.0}}}


@pytest.fixture(scope="module")
def cm():
    spec = importlib.util.spec_from_file_location("g1u_coord_meter", ROOT / "scripts" / "coord_meter.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


_n = {"i": 0}


def rec(mid: str, ts: str, **usage) -> dict:
    """One assistant record of message `mid`; each record has its own uuid."""
    _n["i"] += 1
    return {"type": "assistant", "uuid": f"u{_n['i']}", "timestamp": ts,
            "message": {"id": mid, "model": "m1", "usage": usage}}


def meter(cm, tmp_path: Path, records: list[dict]) -> dict:
    projects = tmp_path / "projects"
    projects.mkdir(exist_ok=True)
    (projects / "s1.jsonl").write_text("\n".join(json.dumps(r) for r in records) + "\n",
                                       encoding="utf-8")
    return cm.meter(projects, ["s1"], START, END, {}, PRICING)


def _assert_unknown(out: dict) -> None:
    block = out["roles"]["coordinator"]
    assert block["tokens"]["total"] is None
    assert block["usd"] is None
    assert out["total"]["tokens"]["total"] is None
    assert out["total"]["usd"] is None


T1, T2, T3 = "2026-11-27T10:00:00Z", "2026-11-27T10:01:00Z", "2026-11-27T10:02:00Z"


@pytest.mark.parametrize("bad", BAD_VALUES, ids=BAD_IDS)
@pytest.mark.parametrize("corrupt_first", [False, True], ids=["corrupt-last", "corrupt-first"])
def test_clean_smaller_and_corrupt_larger_record_is_unknown(cm, tmp_path, bad, corrupt_first):
    clean = rec("m1", T1, input_tokens=100, output_tokens=10)
    corrupt = rec("m1", T2, input_tokens=5000, output_tokens=bad)
    out = meter(cm, tmp_path, [corrupt, clean] if corrupt_first else [clean, corrupt])
    _assert_unknown(out)


@pytest.mark.parametrize("bad", BAD_VALUES, ids=BAD_IDS)
@pytest.mark.parametrize("corrupt_first", [False, True], ids=["corrupt-last", "corrupt-first"])
def test_clean_larger_and_corrupt_smaller_record_is_unknown(cm, tmp_path, bad, corrupt_first):
    clean = rec("m1", T1, input_tokens=5000, output_tokens=400)
    corrupt = rec("m1", T2, input_tokens=10, output_tokens=bad)
    out = meter(cm, tmp_path, [corrupt, clean] if corrupt_first else [clean, corrupt])
    _assert_unknown(out)


@pytest.mark.parametrize("field", ["input_tokens", "output_tokens", "cache_read_input_tokens",
                                   "cache_creation_input_tokens"])
def test_a_rejected_count_in_any_field_of_a_losing_record_is_unknown(cm, tmp_path, field):
    clean = rec("m1", T1, input_tokens=5000, output_tokens=400, cache_read_input_tokens=7,
                cache_creation_input_tokens=3)
    corrupt = rec("m1", T2, **{"input_tokens": 1, field: float("nan")})
    _assert_unknown(meter(cm, tmp_path, [clean, corrupt]))


def test_a_corrupt_duplicate_makes_the_whole_role_total_unknown_even_with_other_clean_messages(
        cm, tmp_path):
    other = rec("m9", T1, input_tokens=70, output_tokens=7)
    clean = rec("m1", T2, input_tokens=5000, output_tokens=400)
    corrupt = rec("m1", T3, input_tokens=1, output_tokens=float("inf"))
    _assert_unknown(meter(cm, tmp_path, [other, clean, corrupt]))


def test_three_records_one_corrupt_in_the_middle_is_unknown(cm, tmp_path):
    a = rec("m1", T1, input_tokens=10, output_tokens=1)
    b = rec("m1", T2, input_tokens=20, output_tokens=-1)
    c = rec("m1", T3, input_tokens=5000, output_tokens=2)
    _assert_unknown(meter(cm, tmp_path, [a, b, c]))


# ---- guards: clean inputs keep today's output ---------------------------------------


def test_guard_clean_duplicates_keep_the_largest_record(cm, tmp_path):
    small = rec("m1", T1, input_tokens=100, output_tokens=10)
    large = rec("m1", T2, input_tokens=100, output_tokens=40)
    for records in ([small, large], [large, small]):
        out = meter(cm, tmp_path, records)
        block = out["roles"]["coordinator"]
        assert block["tokens"]["input"] == 100
        assert block["tokens"]["output"] == 40
        assert block["tokens"]["total"] == 140
        assert block["messages"] == 1


def test_guard_clean_duplicates_break_a_size_tie_by_output(cm, tmp_path):
    more_input = rec("m1", T1, input_tokens=100, output_tokens=10)  # size 110
    more_output = rec("m1", T2, input_tokens=50, output_tokens=60)  # size 110, larger output
    for records in ([more_input, more_output], [more_output, more_input]):
        out = meter(cm, tmp_path, records)
        block = out["roles"]["coordinator"]
        assert (block["tokens"]["input"], block["tokens"]["output"]) == (50, 60)


def test_guard_clean_duplicate_with_absent_and_none_fields_is_still_clean(cm, tmp_path):
    a = rec("m1", T1, input_tokens=100)
    b = rec("m1", T2, input_tokens=100, output_tokens=None, cache_read_input_tokens=5)
    out = meter(cm, tmp_path, [a, b])
    block = out["roles"]["coordinator"]
    assert block["tokens"]["total"] == 105
    assert block["usd"] is not None


def test_guard_clean_duplicates_price_the_chosen_record(cm, tmp_path):
    small = rec("m1", T1, input_tokens=1000, output_tokens=10)
    large = rec("m1", T2, input_tokens=1000, output_tokens=100)
    out = meter(cm, tmp_path, [small, large])
    assert out["roles"]["coordinator"]["usd"] == pytest.approx(1000 * 2.0 / 1e6 + 100 * 10.0 / 1e6)


def test_guard_distinct_messages_each_count_once(cm, tmp_path):
    out = meter(cm, tmp_path, [rec("m1", T1, input_tokens=10, output_tokens=1),
                               rec("m2", T2, input_tokens=20, output_tokens=2)])
    block = out["roles"]["coordinator"]
    assert block["tokens"]["total"] == 33
    assert block["messages"] == 2
