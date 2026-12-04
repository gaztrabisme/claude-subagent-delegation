"""gemini_usage round 2: huge numbers, deep nesting, a total stop rule, and a hygienic real runner (spec: SPEC.md). Offline."""
from __future__ import annotations

import copy
import json
import os
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

from subagent.lane_status import (
    gemini_stop,
    gemini_usage,
    parse_gemini_usage,
    reset_gemini_usage_cache,
)

SAMPLE = json.loads((Path(__file__).parents[1] / "gemini_usage" / "fixtures" / "usage-agy-1.5.json").read_text())
ARGV = ["agy", "--sandbox", "-p", "/usage", "--output-format", "json"]
HUGE = 10**400


@pytest.fixture(autouse=True)
def fresh_cache():
    reset_gemini_usage_cache()
    yield
    reset_gemini_usage_cache()


class Clock:
    now = 1000.0

    def __call__(self):
        return self.now


class Runner:
    def __init__(self, text):
        self.text, self.calls = text, 0

    def __call__(self, argv, **kwargs):
        self.calls += 1
        return self.text


def _with(weekly=None, five=None) -> dict:
    obj = copy.deepcopy(SAMPLE)
    grp = next(g for g in obj["command"]["data"]["groups"] if g["name"] == "Gemini Models")
    b = {x["window"]: x for x in grp["buckets"]}
    if weekly is not None:
        b["weekly"]["remaining_fraction"] = weekly
    if five is not None:
        b["5h"]["remaining_fraction"] = five
    return obj


def _text_with_huge(window: str) -> str:
    """The sample as JSON text with a 400-digit integer as the fraction (json.dumps keeps the int exact)."""
    return json.dumps(_with(**{("weekly" if window == "weekly" else "five"): HUGE}))


# ---- (1) a huge JSON integer is just a bad fraction -----------------------------------------------------------------


@pytest.mark.parametrize("window", ["weekly", "5h"])
@pytest.mark.parametrize("sign", [1, -1])
def test_the_parser_gives_none_for_a_huge_integer_fraction(window, sign):
    obj = _with(**{("weekly" if window == "weekly" else "five"): sign * HUGE})
    assert parse_gemini_usage(obj) is None


@pytest.mark.parametrize("window", ["weekly", "5h"])
def test_the_reader_gives_none_for_a_huge_integer_fraction_and_does_not_cache_it(window):
    clock = Clock()
    assert gemini_usage(runner=Runner(_text_with_huge(window)), clock=clock) is None
    good = Runner(json.dumps(SAMPLE))
    clock.now += 1
    assert gemini_usage(runner=good, clock=clock) is not None
    assert good.calls == 1, "the unusable reading was cached"


# ---- (2) deeply nested runner output --------------------------------------------------------------------------------


@pytest.mark.parametrize("text", ["[" * 100000, '{"a":' * 100000, "[" * 100000 + "]" * 100000,
                                  '{"status":"SUCCESS","x":' + "[" * 100000],
                         ids=["open-brackets", "open-objects", "balanced-brackets", "inside-a-success-object"])
def test_deeply_nested_output_gives_none_uncached(text):
    clock = Clock()
    assert gemini_usage(runner=Runner(text), clock=clock) is None
    good = Runner(json.dumps(SAMPLE))
    clock.now += 1
    assert gemini_usage(runner=good, clock=clock) is not None
    assert good.calls == 1, "deeply nested output was cached or poisoned the reader"


# ---- (3) the stop rule never raises on a reading --------------------------------------------------------------------

READINGS = [
    {"weekly_remaining": HUGE, "five_hour_remaining": 0.5},
    {"weekly_remaining": -HUGE, "five_hour_remaining": HUGE},
    {"weekly_remaining": float("nan"), "five_hour_remaining": float("inf")},
    {"weekly_remaining": "0.1", "five_hour_remaining": None},
    {"weekly_remaining": 0.1, "five_hour_remaining": 0.1, "weekly_resets_at": 5, "five_hour_resets_at": None},
    {"weekly_remaining": 0.1, "five_hour_remaining": 0.1, "weekly_resets_at": "not a time",
     "five_hour_resets_at": "2026-12-04T16:36:36Z"},
    {"weekly_remaining": 0.1, "five_hour_remaining": 0.9},
    {},
    {"kind": "fraction"},
]


@pytest.mark.parametrize("reading", READINGS, ids=range(len(READINGS)))
def test_the_stop_rule_never_raises_and_returns_none_or_a_closure(reading):
    stop = gemini_stop(reading)
    assert stop is None or (stop["state"] == "closed" and isinstance(stop["reason"], str)), stop


def test_the_stop_rule_still_closes_on_a_real_low_reading():
    stop = gemini_stop(parse_gemini_usage(SAMPLE))
    assert stop["state"] == "closed" and stop["closed_until"] == "2026-12-08T11:37:52Z"


# ---- (4) and (5) the real runner ------------------------------------------------------------------------------------


@pytest.fixture
def captured(monkeypatch):
    seen = {}

    def fake_run(argv, *args, **kwargs):
        seen["argv"], seen["args"], seen["kwargs"] = argv, args, kwargs
        return SimpleNamespace(stdout=json.dumps(SAMPLE), stderr="", returncode=0)

    monkeypatch.setattr(subprocess, "run", fake_run)
    monkeypatch.setattr(subprocess, "Popen", lambda *a, **k: pytest.fail("use subprocess.run"))
    monkeypatch.setenv("DEEPSEEK_API_KEY", "n3f-secret-deepseek-value")
    monkeypatch.setenv("ANTHROPIC_AUTH_TOKEN", "n3f-secret-anthropic-value")
    monkeypatch.setenv("SUBAGENT_R2_MARKER", "not-on-the-allowlist")
    monkeypatch.setenv("PATH", os.environ.get("PATH") or "/usr/bin")
    result = gemini_usage()  # no runner: the real one, with subprocess.run captured
    assert result is not None, "the real runner's output was not parsed"
    return seen


def test_the_real_runner_passes_an_explicit_env(captured):
    env = captured["kwargs"].get("env")
    assert isinstance(env, dict), "no explicit env: the child inherits os.environ wholesale"
    assert env != dict(os.environ)


def test_a_provider_key_in_the_parent_does_not_reach_agy(captured):
    env = captured["kwargs"].get("env")
    assert isinstance(env, dict), "no explicit env"
    assert "DEEPSEEK_API_KEY" not in env and "ANTHROPIC_AUTH_TOKEN" not in env
    assert not [n for n in env if any(m in n.upper() for m in ("KEY", "TOKEN", "SECRET", "PASSWORD"))]
    assert all("n3f-secret" not in str(v) for v in env.values())


def test_only_allowlisted_variables_reach_agy_and_path_does(captured):
    env = captured["kwargs"].get("env")
    assert isinstance(env, dict), "no explicit env"
    assert "SUBAGENT_R2_MARKER" not in env, "a variable outside the child-env allowlist reached agy"
    assert "PATH" in env, "agy must still be found"


def test_the_real_runner_uses_a_list_argv_and_no_shell(captured):
    assert captured["argv"] == ARGV and isinstance(captured["argv"], list)
    assert not captured["kwargs"].get("shell")


def test_the_real_runner_sets_a_timeout_and_closes_stdin(captured):
    timeout = captured["kwargs"].get("timeout")
    assert isinstance(timeout, (int, float)) and 0 < timeout <= 120
    assert captured["kwargs"].get("stdin") is subprocess.DEVNULL


def test_the_real_runner_starts_its_own_session(captured):
    assert captured["kwargs"].get("start_new_session") is True


def test_a_timeout_in_the_real_runner_gives_none(monkeypatch):
    def slow(argv, *a, **k):
        raise subprocess.TimeoutExpired(argv, 30)

    monkeypatch.setattr(subprocess, "run", slow)
    assert gemini_usage() is None
