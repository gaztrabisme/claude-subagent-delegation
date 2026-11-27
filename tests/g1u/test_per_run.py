"""G1u spec 1: every per-run `worker_credits` reads `run.usage.credits` through `read_amount`.

A rejected value (NaN, inf, negative, bool, garbage) gives `worker_credits` None and
`worker_credits_invalid: true` on that entry; None credits behave as today; the key is absent
when nothing is rejected.

Sites reached through the real function with a fake Worker or fake agents: `run_round`,
`_parallel_work`, `write_tests_from_outline`, `_run_reviewer`.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from subagent.loop import loop
from tests.conftest import make_settings

from .helpers import (
    BAD_IDS,
    BAD_VALUES,
    FakeAgents,
    make_repo,
    parallel_work,
    review_result,
    single_round,
)


def _unknown_and_flagged(entry: dict) -> None:
    assert entry.get("worker_credits") is None, entry
    assert entry.get("worker_credits_invalid") is True, entry


def _clean(entry: dict, credits) -> None:
    assert entry.get("worker_credits") == credits, entry
    assert "worker_credits_invalid" not in entry, entry


# ---- run_round (the single-worker result) ------------------------------------------


@pytest.mark.parametrize("bad", BAD_VALUES, ids=BAD_IDS)
def test_run_round_rejected_credits_are_none_and_flagged(tmp_path, monkeypatch, bad):
    _unknown_and_flagged(single_round(tmp_path, monkeypatch, bad))


def test_run_round_rejected_credits_do_not_leak_into_the_run_block_total(tmp_path, monkeypatch):
    result = single_round(tmp_path, monkeypatch, float("nan"))
    assert result.get("worker_credits") is None


def test_guard_run_round_valid_credits_are_rounded_and_not_flagged(tmp_path, monkeypatch):
    _clean(single_round(tmp_path, monkeypatch, 2.456), 2.46)


def test_guard_run_round_zero_credits_are_kept(tmp_path, monkeypatch):
    _clean(single_round(tmp_path, monkeypatch, 0.0), 0.0)


def test_guard_run_round_no_credits_means_no_key_and_no_flag(tmp_path, monkeypatch):
    result = single_round(tmp_path, monkeypatch, None)
    assert result.get("worker_credits") is None
    assert "worker_credits_invalid" not in result


# ---- _parallel_work (per task entry) -----------------------------------------------


def _task(result: dict, name: str) -> dict:
    return next(t for t in result["tasks"] if t["name"] == name)


@pytest.mark.parametrize("bad", BAD_VALUES, ids=BAD_IDS)
def test_parallel_entry_with_rejected_credits_is_none_and_flagged(tmp_path, monkeypatch, bad):
    result = parallel_work(tmp_path, monkeypatch, {"a": 1.0, "b": bad})
    _unknown_and_flagged(_task(result, "b"))


@pytest.mark.parametrize("bad", BAD_VALUES, ids=BAD_IDS)
def test_parallel_a_rejected_entry_does_not_flag_its_clean_sibling(tmp_path, monkeypatch, bad):
    result = parallel_work(tmp_path, monkeypatch, {"a": 1.0, "b": bad})
    _clean(_task(result, "a"), 1.0)


def test_guard_parallel_entries_valid_credits_are_rounded_and_not_flagged(tmp_path, monkeypatch):
    result = parallel_work(tmp_path, monkeypatch, {"a": 1.234, "b": 2.0})
    _clean(_task(result, "a"), 1.23)
    _clean(_task(result, "b"), 2.0)


def test_guard_parallel_entry_with_no_credits_has_no_key_and_no_flag(tmp_path, monkeypatch):
    result = parallel_work(tmp_path, monkeypatch, {"a": 1.0, "b": None})
    entry = _task(result, "b")
    assert entry.get("worker_credits") is None
    assert "worker_credits_invalid" not in entry


# ---- write_tests_from_outline (the test writer's result) ---------------------------


def _writer_result(tmp_path, credits) -> dict:
    root, _ = make_repo(tmp_path)
    outline = root / ".subagent" / "outline.md"
    outline.write_text("## tests/test_x.py\n- a case\n", encoding="utf-8")
    fake = FakeAgents(root, [credits])
    server = SimpleNamespace(settings=make_settings(root), registry=fake.server.registry)
    return loop.write_tests_from_outline(root, server, str(outline), [])


@pytest.mark.parametrize("bad", BAD_VALUES, ids=BAD_IDS)
def test_test_writer_rejected_credits_are_none_and_flagged(tmp_path, bad):
    _unknown_and_flagged(_writer_result(tmp_path, bad))


def test_guard_test_writer_valid_credits_are_rounded_and_not_flagged(tmp_path):
    _clean(_writer_result(tmp_path, 1.504), 1.5)


def test_guard_test_writer_no_credits_means_no_key_and_no_flag(tmp_path):
    result = _writer_result(tmp_path, None)
    assert result.get("worker_credits") is None
    assert "worker_credits_invalid" not in result


# ---- _run_reviewer (the review result) ---------------------------------------------


def _review(tmp_path, per_attempt: list) -> dict:
    root = tmp_path / f"reviewed-{len(list(tmp_path.iterdir()))}"
    root.mkdir()
    result = review_result(root, per_attempt)
    assert result["verdict"] == "ok"
    return result


@pytest.mark.parametrize("bad", BAD_VALUES, ids=BAD_IDS)
def test_review_rejected_credits_make_the_total_none_and_flag_the_result(tmp_path, bad):
    _unknown_and_flagged(_review(tmp_path, [bad]))


@pytest.mark.parametrize("bad", BAD_VALUES, ids=BAD_IDS)
def test_review_rejected_retry_credits_make_the_total_none_and_flag_it(tmp_path, bad):
    _unknown_and_flagged(_review(tmp_path, [3.0, bad]))
    _unknown_and_flagged(_review(tmp_path, [bad, 3.0]))


def test_guard_review_known_values_sum_and_are_not_flagged(tmp_path):
    _clean(_review(tmp_path, [1.5]), 1.5)
    _clean(_review(tmp_path, [1.0, 0.5]), 1.5)
    _clean(_review(tmp_path, [None, 2.0]), 2.0)
    _clean(_review(tmp_path, [1.25, None]), 1.25)


def test_guard_review_none_or_zero_total_stays_none_and_is_not_flagged(tmp_path):
    for per_attempt in ([None], [0.0], [None, 0.0]):
        result = _review(tmp_path, per_attempt)
        assert result.get("worker_credits") is None, per_attempt
        assert "worker_credits_invalid" not in result, per_attempt


def test_review_overflowing_total_is_none(tmp_path):
    assert _review(tmp_path, [1e308, 1e308]).get("worker_credits") is None
