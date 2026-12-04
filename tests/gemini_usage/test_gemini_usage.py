"""A Gemini quota reader from `agy --sandbox -p /usage --output-format json` (decisions S189, S242). Spec: SPEC.md. Offline."""
from __future__ import annotations

import copy
import json
import subprocess
from pathlib import Path

import pytest

from subagent.lane_status import (
    gemini_stop,
    gemini_usage,
    parse_gemini_usage,
    reset_gemini_usage_cache,
)

SAMPLE = json.loads((Path(__file__).parent / "fixtures" / "usage-agy-1.5.json").read_text(encoding="utf-8"))
ARGV = ["agy", "--sandbox", "-p", "/usage", "--output-format", "json"]


def _sample() -> dict:
    return copy.deepcopy(SAMPLE)


def _buckets(obj: dict, group: str = "Gemini Models") -> dict:
    grp = next(g for g in obj["command"]["data"]["groups"] if g["name"] == group)
    return {b["window"]: b for b in grp["buckets"]}


def _with(weekly: float | None = None, five: float | None = None) -> dict:
    obj = _sample()
    buckets = _buckets(obj)
    if weekly is not None:
        buckets["weekly"]["remaining_fraction"] = weekly
    if five is not None:
        buckets["5h"]["remaining_fraction"] = five
    return obj


@pytest.fixture(autouse=True)
def fresh_cache():
    reset_gemini_usage_cache()
    yield
    reset_gemini_usage_cache()


class Clock:
    def __init__(self, now: float = 1000.0):
        self.now = now

    def __call__(self) -> float:
        return self.now


class Runner:
    """Stands in for agy: records each argv, returns the sample's text or raises."""

    def __init__(self, text: str | None = None, error: BaseException | None = None):
        self.calls: list[list[str]] = []
        self.text = json.dumps(SAMPLE) if text is None else text
        self.error = error

    def __call__(self, argv, **kwargs):
        self.calls.append(list(argv))
        if self.error is not None:
            raise self.error
        return self.text


# ---- (1) the pure parser ---------------------------------------------------------------------------------------------


def test_the_parser_reads_both_gemini_buckets_from_the_real_sample():
    usage = parse_gemini_usage(SAMPLE)
    assert usage["weekly_remaining"] == pytest.approx(0.2389303594827652)
    assert usage["five_hour_remaining"] == pytest.approx(0.9133009314537048)
    assert usage["weekly_resets_at"] == "2026-12-08T11:37:52Z"
    assert usage["five_hour_resets_at"] == "2026-12-04T16:36:36Z"
    assert usage["kind"] == "fraction"


def test_the_parser_ignores_the_other_model_group():
    obj = _sample()
    other = next(g for g in obj["command"]["data"]["groups"] if g["name"] == "Claude and GPT models")
    for bucket in other["buckets"]:
        bucket["remaining_fraction"] = 0.01
    usage = parse_gemini_usage(obj)
    assert usage["weekly_remaining"] == pytest.approx(0.2389303594827652)


def test_the_parser_takes_the_group_by_name_not_by_position():
    obj = _sample()
    obj["command"]["data"]["groups"].reverse()
    assert parse_gemini_usage(obj)["five_hour_remaining"] == pytest.approx(0.9133009314537048)


@pytest.mark.parametrize("status", ["FAILED", "ERROR", "", None])
def test_a_status_other_than_success_gives_none(status):
    obj = _sample()
    obj["status"] = status
    assert parse_gemini_usage(obj) is None


def test_a_missing_gemini_group_gives_none():
    obj = _sample()
    obj["command"]["data"]["groups"] = [g for g in obj["command"]["data"]["groups"] if g["name"] != "Gemini Models"]
    assert parse_gemini_usage(obj) is None


@pytest.mark.parametrize("window", ["weekly", "5h"])
def test_a_missing_bucket_gives_none(window):
    obj = _sample()
    grp = next(g for g in obj["command"]["data"]["groups"] if g["name"] == "Gemini Models")
    grp["buckets"] = [b for b in grp["buckets"] if b["window"] != window]
    assert parse_gemini_usage(obj) is None


@pytest.mark.parametrize("bad", ["0.5", None, True, [0.5], {"a": 1}, 1.5, -0.1, float("nan")])
@pytest.mark.parametrize("window", ["weekly", "5h"])
def test_a_bad_remaining_fraction_gives_none(window, bad):
    obj = _sample()
    _buckets(obj)[window]["remaining_fraction"] = bad
    assert parse_gemini_usage(obj) is None


@pytest.mark.parametrize("bad", [None, 5, "", "not a time"])
def test_a_bad_reset_time_gives_none(bad):
    obj = _sample()
    _buckets(obj)["weekly"]["reset_time"] = bad
    assert parse_gemini_usage(obj) is None


@pytest.mark.parametrize("junk", [None, [], "text", 5, {}, {"status": "SUCCESS"},
                                  {"status": "SUCCESS", "command": None},
                                  {"status": "SUCCESS", "command": {"data": {"groups": "x"}}},
                                  {"status": "SUCCESS", "command": {"data": {"groups": [None, 3]}}}])
def test_malformed_input_gives_none_and_never_raises(junk):
    assert parse_gemini_usage(junk) is None


# ---- (2) the reader -------------------------------------------------------------------------------------------------


def test_the_reader_runs_exactly_agy_with_sandbox_and_the_usage_command():
    runner = Runner()
    usage = gemini_usage(runner=runner, clock=Clock())
    assert runner.calls == [ARGV], runner.calls
    assert runner.calls[0][1] == "--sandbox", "--sandbox is mandatory"
    assert usage["weekly_remaining"] == pytest.approx(0.2389303594827652)


def test_the_reader_never_starts_agy_when_a_runner_is_given(monkeypatch):
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: pytest.fail("agy was started"))
    monkeypatch.setattr(subprocess, "Popen", lambda *a, **k: pytest.fail("agy was started"))
    assert gemini_usage(runner=Runner(), clock=Clock()) is not None


def test_a_second_read_within_five_minutes_uses_the_cache():
    runner, clock = Runner(), Clock()
    first = gemini_usage(runner=runner, clock=clock)
    clock.now += 299
    second = gemini_usage(runner=runner, clock=clock)
    assert len(runner.calls) == 1, "the reader asked agy again inside the 5 minute window"
    assert second == first


def test_a_read_after_five_minutes_asks_agy_again():
    runner, clock = Runner(), Clock()
    gemini_usage(runner=runner, clock=clock)
    clock.now += 301
    gemini_usage(runner=runner, clock=clock)
    assert len(runner.calls) == 2


def test_the_cache_holds_the_value_even_if_agy_would_now_answer_differently():
    clock = Clock()
    gemini_usage(runner=Runner(), clock=clock)
    low = Runner(text=json.dumps(_with(weekly=0.01)))
    clock.now += 60
    assert gemini_usage(runner=low, clock=clock)["weekly_remaining"] == pytest.approx(0.2389303594827652)
    assert low.calls == []


@pytest.mark.parametrize("error", [subprocess.TimeoutExpired(ARGV, 30), TimeoutError("slow"),
                                   OSError("no agy"), RuntimeError("boom")])
def test_a_runner_failure_or_timeout_gives_none(error):
    assert gemini_usage(runner=Runner(error=error), clock=Clock()) is None


@pytest.mark.parametrize("text", ["", "not json", "[]", json.dumps({**SAMPLE, "status": "FAILED"})])
def test_unusable_output_gives_none(text):
    assert gemini_usage(runner=Runner(text=text), clock=Clock()) is None


def test_a_failure_is_not_cached():
    clock = Clock()
    bad = Runner(error=TimeoutError("slow"))
    assert gemini_usage(runner=bad, clock=clock) is None
    good = Runner()
    clock.now += 1
    assert gemini_usage(runner=good, clock=clock) is not None, "a failure was cached"
    assert len(good.calls) == 1


def test_unusable_output_is_not_cached_either():
    clock = Clock()
    assert gemini_usage(runner=Runner(text="not json"), clock=clock) is None
    good = Runner()
    clock.now += 1
    assert gemini_usage(runner=good, clock=clock) is not None
    assert len(good.calls) == 1


def test_resetting_the_cache_forces_a_new_read():
    runner, clock = Runner(), Clock()
    gemini_usage(runner=runner, clock=clock)
    reset_gemini_usage_cache()
    gemini_usage(runner=runner, clock=clock)
    assert len(runner.calls) == 2


# ---- (3) the stop rule ----------------------------------------------------------------------------------------------


def test_the_real_sample_closes_the_lane_on_the_weekly_bucket():
    stop = gemini_stop(parse_gemini_usage(SAMPLE))  # weekly 0.2389 is under 0.25
    assert stop["state"] == "closed"
    assert "weekly" in stop["reason"].lower()
    assert stop["closed_until"] == "2026-12-08T11:37:52Z"


def test_the_five_hour_bucket_closes_the_lane_until_its_own_reset():
    stop = gemini_stop(parse_gemini_usage(_with(weekly=0.9, five=0.10)))
    assert stop["state"] == "closed"
    assert "5h" in stop["reason"].lower()
    assert stop["closed_until"] == "2026-12-04T16:36:36Z"


def test_both_buckets_low_names_both_and_waits_for_the_later_reset():
    stop = gemini_stop(parse_gemini_usage(_with(weekly=0.10, five=0.05)))
    assert "weekly" in stop["reason"].lower() and "5h" in stop["reason"].lower()
    assert stop["closed_until"] == "2026-12-08T11:37:52Z"


@pytest.mark.parametrize("weekly,five", [(0.25, 0.15), (0.26, 0.16), (1.0, 1.0), (0.25, 0.9), (0.9, 0.15)])
def test_at_or_above_the_thresholds_the_lane_stays_open(weekly, five):
    assert gemini_stop(parse_gemini_usage(_with(weekly=weekly, five=five))) is None


@pytest.mark.parametrize("weekly,five,bucket", [(0.2499, 0.9, "weekly"), (0.9, 0.1499, "5h"), (0.0, 0.9, "weekly")])
def test_just_under_a_threshold_closes_it(weekly, five, bucket):
    stop = gemini_stop(parse_gemini_usage(_with(weekly=weekly, five=five)))
    assert stop is not None and bucket in stop["reason"].lower()


def test_no_reading_never_closes_a_lane():
    assert gemini_stop(None) is None


def test_the_rule_is_pure(monkeypatch):
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: pytest.fail("the stop rule must not start anything"))
    usage = parse_gemini_usage(SAMPLE)
    before = copy.deepcopy(usage)
    gemini_stop(usage)
    assert usage == before

