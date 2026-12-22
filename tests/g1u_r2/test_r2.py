"""G1u round 2 (see SPEC.md): extras key optional, parallel autopilot credits unknown, log and summary."""

from __future__ import annotations

import json
import re
from types import SimpleNamespace

import pytest

from subagent.loop import loop
from subagent.loop.events import END_MARKER
from tests.conftest import make_settings

from ..g1u.helpers import BAD_IDS, BAD_VALUES, make_repo, parallel_work, worker_class

# ---- item 1: extras without `credits_invalid` ---------------------------------------


def _stub_autopilot(tmp_path, monkeypatch, extras, hand_back, rounds):
    root, _ = make_repo(tmp_path)
    settings = make_settings(root)
    object.__setattr__(settings.loop, "auto_review", False)
    trace = SimpleNamespace(set_context=lambda **kw: None, delegation=lambda **rec: None)
    server = SimpleNamespace(settings=settings, registry=SimpleNamespace(trace=trace))
    monkeypatch.setattr(loop, "_prepare_tests", lambda *a, **k: (hand_back, extras))
    monkeypatch.setattr(loop, "open_live_view", lambda *a, **k: None)
    monkeypatch.setattr(loop, "_write_delegation", lambda *a, **k: None)
    it = iter(rounds)
    monkeypatch.setattr(loop, "run_round", lambda *a, **k: next(it))
    args = SimpleNamespace(
        plan=str(root / ".subagent" / "plans" / "single.md"), parallel=None, test_outline=None,
        tier="normal", model=None, provider=None, continue_session=False, feedback=None,
        feedback_file=None, test_output="",
    )
    return loop.autopilot(root, server, args, "run-r2")


def _extras_without_key():
    return {"test_review": None, "credits": [0.5], "test_writer": None, "blocks": []}


def test_autopilot_final_works_when_extras_lack_credits_invalid(tmp_path, monkeypatch):
    result = _stub_autopilot(tmp_path, monkeypatch, _extras_without_key(), None,
                             [{"status": "done", "worker_credits": 1.0, "_runs": []}])
    assert result["status"] == "done"
    assert result["worker_credits"] == 1.5


def test_autopilot_handback_works_when_extras_lack_credits_invalid(tmp_path, monkeypatch):
    result = _stub_autopilot(tmp_path, monkeypatch, _extras_without_key(),
                             {"status": "tests_questioned"}, [])
    assert result["status"] == "tests_questioned"
    assert result["worker_credits"] == 0.5


# ---- item 2: parallel results ------------------------------------------------------


@pytest.mark.parametrize("bad", BAD_VALUES, ids=BAD_IDS)
def test_parallel_result_has_top_level_flag_and_no_total(tmp_path, monkeypatch, bad):
    result = parallel_work(tmp_path, monkeypatch, {"a": 1.0, "b": bad})
    assert result.get("worker_credits_invalid") is True
    assert result.get("worker_credits") is None
    assert any(t.get("worker_credits_invalid") is True for t in result["tasks"])


@pytest.mark.parametrize("bad", BAD_VALUES, ids=BAD_IDS)
def test_parallel_result_flag_when_invalid_entry_is_first(tmp_path, monkeypatch, bad):
    result = parallel_work(tmp_path, monkeypatch, {"a": bad, "b": 2.0})
    assert result.get("worker_credits_invalid") is True
    assert result.get("worker_credits") is None


def test_guard_clean_parallel_result_has_no_flag(tmp_path, monkeypatch):
    result = parallel_work(tmp_path, monkeypatch, {"a": 1.25, "b": 2.0})
    assert "worker_credits_invalid" not in result
    assert result["worker_credits"] == 3.25


def test_guard_parallel_tasks_without_credits_drop_out(tmp_path, monkeypatch):
    result = parallel_work(tmp_path, monkeypatch, {"a": 1.5, "b": None})
    assert result["worker_credits"] == 1.5
    assert "worker_credits_invalid" not in result


# ---- item 2: through the real autopilot with `parallel` ----------------------------


def _parallel_autopilot(tmp_path, monkeypatch, credits, *, review_credits=None):
    root, tasks = make_repo(tmp_path)
    manifest = root / ".subagent" / "parallel.json"
    manifest.write_text(json.dumps({"tasks": tasks}), encoding="utf-8")
    settings = make_settings(root)
    object.__setattr__(settings.loop, "auto_review", review_credits is not None)
    # S0 3b: no whole-suite default; these tests cover credits with an explicit check.
    object.__setattr__(settings.loop, "test_cmd", "true")
    trace = SimpleNamespace(set_context=lambda **kw: None, delegation=lambda **rec: None)
    server = SimpleNamespace(settings=settings,
                             registry=SimpleNamespace(trace=trace, agents=lambda: []))
    if review_credits is not None:
        monkeypatch.setattr(
            loop, "do_review",
            lambda *a, **k: {"verdict": "ok", "issues": [], "_runs": [],
                             "worker_credits": review_credits})
    monkeypatch.setattr(loop, "Worker",
                        worker_class({"build a": credits.get("a"), "build b": credits.get("b")}))
    monkeypatch.setattr(loop, "open_live_view", lambda *a, **k: None)
    monkeypatch.setattr(loop, "_write_delegation", lambda *a, **k: None)
    args = SimpleNamespace(
        plan=None, parallel=str(manifest), test_outline=None, tier="normal", model=None,
        provider=None, continue_session=False, feedback=None, feedback_file=None,
        test_output="", override_envelope=None,
    )
    return loop.autopilot(root, server, args, "run-r2p"), root


@pytest.mark.parametrize("bad", BAD_VALUES, ids=BAD_IDS)
def test_autopilot_parallel_final_credits_unknown(tmp_path, monkeypatch, bad):
    result, _ = _parallel_autopilot(tmp_path, monkeypatch, {"a": 1.0, "b": bad})
    assert result["status"] == "done", result
    assert result.get("worker_credits") is None


@pytest.mark.parametrize("bad", BAD_VALUES, ids=BAD_IDS)
def test_autopilot_parallel_round_summary_marks_credits_invalid(tmp_path, monkeypatch, bad):
    result, _ = _parallel_autopilot(tmp_path, monkeypatch, {"a": 1.0, "b": bad})
    assert result["rounds"][0].get("credits_invalid") is True
    assert "credits" not in result["rounds"][0]


def test_guard_autopilot_parallel_clean_totals_match_fuse(tmp_path, monkeypatch):
    result, _ = _parallel_autopilot(tmp_path, monkeypatch, {"a": 1.25, "b": 2.0})
    assert result["worker_credits"] == 3.25
    assert result["rounds"][0]["credits"] == 3.25
    assert "credits_invalid" not in result["rounds"][0]


def test_guard_autopilot_parallel_tasks_without_credits_drop_out(tmp_path, monkeypatch):
    result, _ = _parallel_autopilot(tmp_path, monkeypatch, {"a": 1.5, "b": None})
    assert result["worker_credits"] == 1.5


def test_handback_total_is_none_when_extras_flag_invalid(tmp_path, monkeypatch):
    extras = {"test_review": None, "credits": [0.5], "test_writer": None, "blocks": [],
              "credits_invalid": True}
    result = _stub_autopilot(tmp_path, monkeypatch, extras, {"status": "tests_questioned"}, [])
    assert result.get("worker_credits") is None


# ---- item 3: log line ---------------------------------------------------------------


def _end_line(root) -> str:
    text = (root / ".subagent" / "logs" / "parallel.log").read_text(encoding="utf-8")
    lines = [ln for ln in text.splitlines() if END_MARKER in ln]
    assert lines, text
    return lines[-1]


@pytest.mark.parametrize("bad", BAD_VALUES, ids=BAD_IDS)
def test_parallel_log_says_unknown_not_a_number(tmp_path, monkeypatch, bad):
    parallel_work(tmp_path, monkeypatch, {"a": 1.0, "b": bad})
    line = _end_line(tmp_path / "repo")
    assert "AI credits unknown" in line
    assert not re.search(r"AI credits\s+\d", line)


def test_guard_parallel_log_prints_clean_total(tmp_path, monkeypatch):
    parallel_work(tmp_path, monkeypatch, {"a": 1.25, "b": 2.0})
    assert "AI credits 3.25" in _end_line(tmp_path / "repo")


def test_guard_parallel_log_omits_credits_when_none_reported(tmp_path, monkeypatch):
    parallel_work(tmp_path, monkeypatch, {"a": None, "b": None})
    assert "AI credits" not in _end_line(tmp_path / "repo")


# ---- item 4: round summary ---------------------------------------------------------


def test_round_brief_marks_invalid_credits():
    brief = loop._round_brief(1, {"status": "done", "worker_credits": None,
                                  "worker_credits_invalid": True})
    assert brief.get("credits_invalid") is True
    assert "credits" not in brief


def test_round_brief_key_absent_when_clean():
    brief = loop._round_brief(1, {"status": "done", "worker_credits": 1.5})
    assert "credits_invalid" not in brief
    assert brief["credits"] == 1.5


def test_round_brief_key_absent_when_no_credits_reported():
    brief = loop._round_brief(1, {"status": "done"})
    assert "credits_invalid" not in brief
    assert "credits" not in brief


# ---- reviewers' B2 probe: a priced code review must not hide an invalid task -------


@pytest.mark.parametrize("position", ["a", "b"])
@pytest.mark.parametrize("bad", BAD_VALUES, ids=BAD_IDS)
def test_autopilot_parallel_invalid_task_with_priced_review_is_unknown(
        tmp_path, monkeypatch, bad, position):
    credits = {"a": 1.0, "b": 1.0, position: bad}
    result, _ = _parallel_autopilot(tmp_path, monkeypatch, credits, review_credits=0.25)
    assert result["status"] == "done", result
    assert result["review"]["cycles"] == 1
    assert result.get("worker_credits") is None


def test_guard_autopilot_parallel_clean_tasks_with_priced_review_sum(tmp_path, monkeypatch):
    result, _ = _parallel_autopilot(tmp_path, monkeypatch, {"a": 1.0, "b": 2.0},
                                    review_credits=0.25)
    assert result["review"]["cycles"] == 1
    assert result["worker_credits"] == 3.25
