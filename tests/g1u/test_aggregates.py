"""G1u spec 2: an aggregate of `worker_credits` entries is None when any contributing entry
carries `worker_credits_invalid: true`; entries with no credits still drop out; clean inputs
give today's output.

Reached through the real functions: `_parallel_work` (its total) and `autopilot` (the hand-back
total, the final total and `extras["credits"]` from the test writer, the reviews and the fix),
with `write_tests_from_outline`, `do_test_review`, `do_review` and `run_round` replaced by fakes
that return result dicts (no CLI is needed to reach the aggregation lines).
"""

from __future__ import annotations

import itertools
from types import SimpleNamespace

import pytest

from subagent.loop import loop
from tests.conftest import make_settings

from .helpers import BAD_IDS, BAD_VALUES, make_repo, parallel_work

INVALID = {"worker_credits": None, "worker_credits_invalid": True}


def _ok(credits):
    """A result entry carrying `credits` (None means: no credits reported)."""
    return {} if credits is None else {"worker_credits": credits}


# ---- _parallel_work total ----------------------------------------------------------


@pytest.mark.parametrize("bad", BAD_VALUES, ids=BAD_IDS)
def test_parallel_total_is_none_when_one_entry_is_invalid(tmp_path, monkeypatch, bad):
    result = parallel_work(tmp_path, monkeypatch, {"a": 1.0, "b": bad})
    assert result.get("worker_credits") is None


@pytest.mark.parametrize("bad", BAD_VALUES, ids=BAD_IDS)
def test_parallel_total_is_none_when_the_invalid_entry_is_first(tmp_path, monkeypatch, bad):
    result = parallel_work(tmp_path, monkeypatch, {"a": bad, "b": 2.0})
    assert result.get("worker_credits") is None


def test_guard_parallel_total_sums_clean_entries(tmp_path, monkeypatch):
    assert parallel_work(tmp_path, monkeypatch, {"a": 1.25, "b": 2.0})["worker_credits"] == 3.25


def test_guard_parallel_entries_without_credits_drop_out_of_the_total(tmp_path, monkeypatch):
    assert parallel_work(tmp_path, monkeypatch, {"a": 1.5, "b": None})["worker_credits"] == 1.5


def test_guard_parallel_total_is_none_when_no_entry_has_credits(tmp_path, monkeypatch):
    assert parallel_work(tmp_path, monkeypatch, {"a": None, "b": None}).get("worker_credits") is None


# ---- autopilot harness -------------------------------------------------------------


class Env:
    """The real `loop.autopilot`, with the worker-running functions replaced by fakes."""

    def __init__(self, tmp_path, monkeypatch, *, writer=None, reviews=(), fixes=(), rounds=(),
                 code_reviews=(), loop_overrides=None):
        self.root, _ = make_repo(tmp_path)
        self.records: list[dict] = []
        settings = make_settings(self.root)
        for key, value in (loop_overrides or {}).items():
            assert hasattr(settings.loop, key), key
            object.__setattr__(settings.loop, key, value)
        trace = SimpleNamespace(set_context=lambda **kw: None,
                                delegation=lambda **rec: self.records.append(rec))
        self.server = SimpleNamespace(settings=settings, registry=SimpleNamespace(trace=trace))
        calls = {"w": 0, "r": 0, "round": 0, "cr": 0}
        writers = [writer, *fixes] if writer is not None else []
        review_list = list(reviews)

        def fake_writer(root, server, outline, plans, issues=None, target=None):
            i = calls["w"]
            calls["w"] += 1
            return dict(writers[min(i, len(writers) - 1)], files=["tests/test_x.py"])

        def fake_test_review(root, server, tier, plans, model=None, force=False):
            i = calls["r"]
            calls["r"] += 1
            if not review_list:
                return {"verdict": "ok", "issues": []}
            return dict(review_list[min(i, len(review_list) - 1)])

        def fake_round(root, server, args, live_view=True, goal=None):
            i = calls["round"]
            calls["round"] += 1
            entry = dict(rounds[min(i, len(rounds) - 1)])
            return {"status": "done", "summary": "s", "checkpoint": None, "_runs": [], **entry}

        def fake_code_review(root, server, tier="normal", model=None, base_id=None):
            i = calls["cr"]
            calls["cr"] += 1
            extra = code_reviews[min(i, len(code_reviews) - 1)] if code_reviews else {}
            return {"verdict": "ok", "issues": [], "_runs": [], **extra}

        monkeypatch.setattr(loop, "write_tests_from_outline", fake_writer)
        monkeypatch.setattr(loop, "do_test_review", fake_test_review)
        monkeypatch.setattr(loop, "run_round", fake_round)
        monkeypatch.setattr(loop, "do_review", fake_code_review)
        self.plan = self.root / ".subagent" / "plans" / "single.md"
        self.outline = self.root / ".subagent" / "outline.md"
        self.outline.write_text("## tests/test_x.py\n- case\n", encoding="utf-8")

    def run(self, *, outline=True) -> dict:
        args = SimpleNamespace(
            plan=str(self.plan), parallel=None, test_outline=str(self.outline) if outline else None,
            tier="normal", model=None, provider=None, continue_session=False, feedback=None,
            feedback_file=None, test_output="",
        )
        return loop.autopilot(self.root, self.server, args, "run-1")


def _writer(credits, **extra):
    return {"status": "done", **_ok(credits), **extra}


def _review(credits, verdict="ok", issues=None, **extra):
    return {"verdict": verdict, "issues": issues or [], **_ok(credits), **extra}


WRONG = [{"severity": "high", "kind": "wrong_test", "file": "t.py", "line": 1, "issue": "bad"}]


# ---- autopilot hand-back total (the test phase stops the run) ----------------------


def _handback(tmp_path, monkeypatch, w1, r1, w2, r2) -> dict:
    """writer -> review finds wrong tests -> fix -> review still finds wrong tests."""
    env = Env(tmp_path, monkeypatch, writer=w1, fixes=[w2],
              reviews=[dict(r1, verdict="concerns", issues=WRONG),
                       dict(r2, verdict="concerns", issues=WRONG)])
    result = env.run()
    assert result["status"] == "tests_questioned", result
    return result


def test_guard_handback_total_sums_the_clean_parts(tmp_path, monkeypatch):
    result = _handback(tmp_path, monkeypatch, _writer(1.0), _review(0.5), _writer(0.25),
                       _review(0.25))
    assert result["worker_credits"] == 2.0
    assert "worker_credits_invalid" not in result


def test_guard_handback_entries_without_credits_drop_out(tmp_path, monkeypatch):
    result = _handback(tmp_path, monkeypatch, _writer(None), _review(0.5), _writer(0.25),
                       _review(None))
    assert result["worker_credits"] == 0.75


@pytest.mark.parametrize("slot", ["writer", "review", "fix", "review2"])
def test_handback_total_is_none_when_any_part_is_invalid(tmp_path, monkeypatch, slot):
    parts = {"writer": _writer(1.0), "review": _review(0.5), "fix": _writer(0.25),
             "review2": _review(0.25)}
    parts[slot] = {**parts[slot], **INVALID}
    result = _handback(tmp_path, monkeypatch, parts["writer"], parts["review"], parts["fix"],
                       parts["review2"])
    assert result.get("worker_credits") is None


def test_handback_total_is_none_when_the_writer_alone_failed_with_an_invalid_entry(tmp_path,
                                                                                   monkeypatch):
    env = Env(tmp_path, monkeypatch, writer={"status": "test_writer_error", **INVALID})
    result = env.run()
    assert result["status"] == "test_writer_error"
    assert result.get("worker_credits") is None


def test_guard_handback_after_a_clean_writer_failure_keeps_its_credits(tmp_path, monkeypatch):
    env = Env(tmp_path, monkeypatch, writer={"status": "test_writer_error", "worker_credits": 0.75})
    assert env.run()["worker_credits"] == 0.75


# ---- autopilot final total (rounds, reviews, test phase) ---------------------------


def _final(tmp_path, monkeypatch, *, writer, review, rnd, code_review) -> dict:
    env = Env(tmp_path, monkeypatch, writer=writer, reviews=[review], rounds=[rnd],
              code_reviews=[code_review], loop_overrides={"auto_review": True})
    result = env.run()
    assert result["status"] == "done", result
    return result


def test_guard_final_total_sums_every_clean_source(tmp_path, monkeypatch):
    result = _final(tmp_path, monkeypatch, writer=_writer(1.0), review=_review(0.5),
                    rnd=_ok(2.0), code_review=_review(0.25))
    assert result["worker_credits"] == 3.75


def test_guard_final_entries_without_credits_drop_out(tmp_path, monkeypatch):
    result = _final(tmp_path, monkeypatch, writer=_writer(None), review=_review(None),
                    rnd=_ok(2.0), code_review=_review(None))
    assert result["worker_credits"] == 2.0


@pytest.mark.parametrize("slot", ["writer", "test_review", "round", "code_review"])
def test_final_total_is_none_when_any_source_is_invalid(tmp_path, monkeypatch, slot):
    parts = {"writer": _writer(1.0), "test_review": _review(0.5), "round": _ok(2.0),
             "code_review": _review(0.25)}
    parts[slot] = {**parts[slot], **INVALID}
    result = _final(tmp_path, monkeypatch, writer=parts["writer"], review=parts["test_review"],
                    rnd=parts["round"], code_review=parts["code_review"])
    assert result.get("worker_credits") is None


@pytest.mark.parametrize("order", list(itertools.permutations(["ok", "bad", "none"])))
def test_final_total_does_not_depend_on_the_order_of_the_entries(tmp_path, monkeypatch, order):
    """Three rounds (each but the last fails its tests): one clean, one invalid, one with no credits."""
    by_kind = {"ok": _ok(1.0), "bad": dict(INVALID), "none": {}}
    rounds = [{"status": "tests_failed", **by_kind[order[0]]},
              {"status": "tests_failed", **by_kind[order[1]]},
              {"status": "done", **by_kind[order[2]]}]
    env = Env(tmp_path, monkeypatch, rounds=rounds,
              loop_overrides={"auto_review": False, "auto_max_rounds": 3})
    result = env.run(outline=False)
    assert result.get("worker_credits") is None


def test_guard_final_total_two_clean_rounds_sum(tmp_path, monkeypatch):
    env = Env(tmp_path, monkeypatch,
              rounds=[{"status": "tests_failed", "worker_credits": 1.0}, {"worker_credits": 0.5}],
              loop_overrides={"auto_review": False, "auto_max_rounds": 3})
    assert env.run(outline=False)["worker_credits"] == 1.5


# ---- the delegation record's own credits total stays as G1t round 2 left it --------


def test_guard_delegation_credits_total_is_none_for_a_rejected_block_credit():
    block = {"run_id": "r", "provider": "p", "usage": {}, "credits": float("nan"), "cost": None}
    record = loop._delegation_record(
        mode="auto", status="done", stopped_because=None, changed_files=None, wall_seconds=1,
        rounds=[], reviews=[], test_writer=None, blocks=[block])
    assert record["credits_total"] is None
