"""The antigravity harness's parse_events on the spike's success, error, quota and tool streams
(SPEC section 4). Fixtures: tests/p4c/fixtures (no key of any kind in them)."""

from __future__ import annotations

import json

import pytest

from subagent.vm import RunResult
from tests.conftest import make_settings

from .conftest import CONVERSATION, FIXTURES, agy_table, fixture_text

NAME = "gem"


@pytest.fixture
def agy_cfg(tmp_path):
    settings = make_settings(tmp_path, providers={NAME: agy_table()})
    return settings.provider(NAME)


@pytest.fixture
def agy(agy_cfg):
    from subagent import container_driver as cd

    return cd.harness_for(agy_cfg)


def _run(name: str | None, exit_code: int | None = 0, *, stderr: str | None = None,
         timed_out: bool = False, stdout: str | None = None) -> RunResult:
    if stdout is None:
        stdout = fixture_text(f"{name}.stdout.jsonl") if name else ""
    if stderr is None:
        path = FIXTURES / f"{name}.stderr.txt" if name else None
        stderr = path.read_text(encoding="utf-8") if path and path.exists() else ""
    return RunResult(exit_code=exit_code, stdout=stdout, stderr=stderr, timed_out=timed_out,
                     container="subagent-run-1")


def _results(events):
    return [e for e in events if e.get("type") == "result"]


def _blocks(events, kind):
    out = []
    for event in events:
        content = (event.get("message") or {}).get("content") or []
        out.extend(b for b in content if isinstance(b, dict) and b.get("type") == kind)
    return out


# --- success ---------------------------------------------------------------------------


def test_success_translates_to_init_text_and_one_successful_result(agy):
    events = agy.parse_events(_run("success"))
    assert [e["type"] for e in events] == ["system", "assistant", "result"]
    init = events[0]
    assert init["subtype"] == "init" and init["session_id"] == CONVERSATION
    assert _blocks(events, "text") == [{"type": "text", "text": "ok\n"}]
    (result,) = _results(events)
    assert result["is_error"] is False
    assert result["subtype"] == "success"
    assert result["result"] == "ok\n"
    assert result["session_id"] == CONVERSATION
    assert result["num_turns"] == 1
    assert result["usage"] == {"input_tokens": 9141, "cache_read_input_tokens": 0,
                               "output_tokens": 1}


def test_the_result_event_is_last(agy):
    for name, code in (("success", 0), ("error", 3), ("quota", 3), ("tool", 0)):
        events = agy.parse_events(_run(name, code))
        assert events[-1]["type"] == "result", name
        assert len(_results(events)) == 1, name


def test_two_parses_do_not_share_usage_state(agy):
    """Each container run is a fresh agy: no cumulative counters carry over between parses."""
    first = _results(agy.parse_events(_run("success")))[0]["usage"]
    second = _results(agy.parse_events(_run("success")))[0]["usage"]
    assert first == second == {"input_tokens": 9141, "cache_read_input_tokens": 0,
                               "output_tokens": 1}


def test_a_success_stream_with_a_nonzero_exit_is_an_error(agy):
    (result,) = _results(agy.parse_events(_run("success", 3, stderr="error: late failure\n")))
    assert result["is_error"] is True
    assert result["subtype"] == "error"
    assert "late failure" in result["error"]


# --- error and quota -------------------------------------------------------------------


def test_the_invalid_key_error_is_an_error_result_with_its_message(agy):
    events = agy.parse_events(_run("error", 3))
    (result,) = _results(events)
    assert result["is_error"] is True
    assert result["subtype"] == "error"
    assert "API key not valid" in result["error"]
    assert result["usage"] == {"input_tokens": 0, "cache_read_input_tokens": 0,
                               "output_tokens": 0}
    assert _blocks(events, "text") == []


def test_the_quota_error_is_classified_as_an_antigravity_quota_refusal(agy, agy_cfg):
    from subagent.providers.antigravity import ANTIGRAVITY_PROVIDER

    events = agy.parse_events(_run("quota", 3))
    (result,) = _results(events)
    assert result["is_error"] is True
    assert "quota" in result["error"].lower()
    refusal = ANTIGRAVITY_PROVIDER.refusal(agy_cfg, events)
    assert refusal is not None and refusal.code == "antigravity_quota"


# --- tools -----------------------------------------------------------------------------


def test_tool_steps_become_tool_use_and_tool_result_blocks(agy):
    events = agy.parse_events(_run("tool"))
    uses = _blocks(events, "tool_use")
    assert [u["name"] for u in uses] == ["run_command", "view_file", "run_command"]
    assert [u["id"] for u in uses] == [f"{CONVERSATION}:2", f"{CONVERSATION}:3",
                                       f"{CONVERSATION}:4"]
    assert uses[0]["input"] == {"CommandLine": "ls -la"}
    assert uses[1]["input"] == {"AbsolutePath": "/workspace/README.md"}
    results = _blocks(events, "tool_result")
    done = {r["tool_use_id"]: r for r in results}
    assert done[f"{CONVERSATION}:2"]["is_error"] is False
    assert "README.md" in done[f"{CONVERSATION}:2"]["content"]
    assert done[f"{CONVERSATION}:3"]["content"] == "hello world\n"
    assert done[f"{CONVERSATION}:3"]["is_error"] is False
    for r in results:
        if r["tool_use_id"] == f"{CONVERSATION}:4":
            assert r["is_error"] is True  # an ERROR step, if translated, is an error


def test_the_tool_stream_ends_in_success_with_its_text_and_usage(agy):
    events = agy.parse_events(_run("tool"))
    assert "".join(b["text"] for b in _blocks(events, "text")) == "Reviewed README.md.\n"
    (result,) = _results(events)
    assert result["is_error"] is False
    assert result["result"] == "Reviewed README.md.\n"
    assert result["usage"] == {"input_tokens": 18800 - 4000, "cache_read_input_tokens": 4000,
                               "output_tokens": 100 + 32}


def test_tool_parameters_are_not_treated_as_a_sandbox_bypass_in_the_container(agy):
    """The stream drops BypassSandbox (SPIKE section 6); the ordinary tool stream must run to its
    own result, never to the host driver's sandbox_bypass ending."""
    (result,) = _results(agy.parse_events(_run("tool")))
    assert result.get("error_kind") != "sandbox_bypass"


# --- broken streams --------------------------------------------------------------------


def test_no_result_and_a_nonzero_exit_is_one_error_result(agy):
    events = agy.parse_events(_run(None, 137, stderr="Killed\n", stdout=""))
    (result,) = _results(events)
    assert result["is_error"] is True
    assert "137" in result["error"] or "Killed" in result["error"]


def test_no_result_and_a_zero_exit_is_still_an_error(agy):
    lines = fixture_text("success.stdout.jsonl").splitlines()
    cut = "\n".join(line for line in lines if '"event":"result"' not in line) + "\n"
    (result,) = _results(agy.parse_events(_run(None, 0, stdout=cut, stderr="")))
    assert result["is_error"] is True


def test_a_timed_out_run_is_an_error_result(agy):
    lines = fixture_text("success.stdout.jsonl").splitlines()
    partial = "\n".join(lines[:2]) + "\n"
    events = agy.parse_events(_run(None, None, stdout=partial, stderr="", timed_out=True))
    results = _results(events)
    assert results and results[-1]["is_error"] is True
    assert all(r["is_error"] for r in results)


def test_non_json_and_non_object_lines_are_skipped(agy):
    noisy = ("agy: starting\n[1, 2]\n\"text\"\n{not json\n"
             + fixture_text("success.stdout.jsonl") + "trailing noise\n")
    events = agy.parse_events(_run(None, 0, stdout=noisy, stderr=""))
    (result,) = _results(events)
    assert result["is_error"] is False and result["result"] == "ok\n"


def test_events_are_plain_json_objects(agy):
    for name in ("success", "error", "tool"):
        for event in agy.parse_events(_run(name, 0 if name != "error" else 3)):
            assert isinstance(event, dict)
            json.dumps(event)
