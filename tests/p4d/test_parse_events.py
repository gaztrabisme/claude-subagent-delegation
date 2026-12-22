"""The dsh harness's parse_events: the host DshTranslator over a finished container run, with no
guard-readiness gate (SPEC section 4). Fixtures: tests/p4d/fixtures (no key of any kind)."""

from __future__ import annotations

import json

import pytest

from subagent.vm import RunResult
from tests.conftest import make_settings

from .conftest import SESSION, dsh_table, fixture_text

NAME = "ds"
USAGE_KEYS = ["cache_read", "cache_write", "input", "output", "reasoning"]


@pytest.fixture
def dsh_cfg(tmp_path):
    settings = make_settings(tmp_path, providers={NAME: dsh_table()})
    return settings.provider(NAME)


@pytest.fixture
def dsh(dsh_cfg):
    from subagent import container_driver as cd

    return cd.harness_for(dsh_cfg)


def _run(name: str | None, exit_code: int | None = 0, *, stderr: str = "",
         timed_out: bool = False, stdout: str | None = None) -> RunResult:
    if stdout is None:
        stdout = fixture_text(f"{name}.stdout.jsonl") if name else ""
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


SUCCESS_USAGE = {"input_tokens": 200, "output_tokens": 10, "cache_read_input_tokens": 0,
                 "cache_creation_input_tokens": 0, "reasoning_output_tokens": 0}


# --- success ---------------------------------------------------------------------------


def test_success_translates_init_tool_use_tool_result_text_and_one_result(dsh):
    events = dsh.parse_events(_run("success"))
    init = events[0]
    assert init["type"] == "system" and init["subtype"] == "init"
    assert init["session_id"] == SESSION
    (use,) = _blocks(events, "tool_use")
    assert use["id"] == "toolu_1" and use["name"] == "Bash"
    assert use["input"]["command"].startswith("echo hi")
    (res,) = _blocks(events, "tool_result")
    assert res["tool_use_id"] == "toolu_1" and res["is_error"] is False
    assert "aarch64" in res["content"]
    assert _blocks(events, "text") == [{"type": "text", "text": "ok"}]
    assert events[-1]["type"] == "result"
    (result,) = _results(events)
    assert result["is_error"] is False
    assert result["subtype"] == "success"
    assert result["result"] == "ok"
    assert result["session_id"] == SESSION
    assert result["num_turns"] == 1
    assert result["usage"] == SUCCESS_USAGE
    assert "usage_unreported" not in result


def test_success_matches_the_host_translator_event_for_event(dsh):
    """The container parse is the host DshTranslator, fed line by line, then finish()."""
    from subagent.providers.base import Session
    from subagent.providers.dsh import DshTranslator

    translator = DshTranslator(Session(provider="dsh"))
    expected = []
    for line in fixture_text("success.stdout.jsonl").splitlines():
        expected.extend(translator.feed(json.loads(line)))
    expected.append(translator.finish(0, ""))
    assert dsh.parse_events(_run("success")) == expected


def test_each_step_reports_its_usage_on_an_assistant_event(dsh):
    usages = [(e["message"]["usage"]["input_tokens"], e["message"]["usage"]["output_tokens"])
              for e in dsh.parse_events(_run("success"))
              if e.get("type") == "assistant" and "usage" in e.get("message", {})]
    assert usages == [(120, 6), (80, 4)]


def test_two_parses_do_not_share_state(dsh):
    """Each container run is a fresh dsh: no counters or session carry over between parses."""
    first = _results(dsh.parse_events(_run("success")))[0]
    second = _results(dsh.parse_events(_run("success")))[0]
    assert first == second
    assert second["usage"] == SUCCESS_USAGE and second["num_turns"] == 1


def test_text_that_arrives_only_in_the_final_event_is_kept(dsh):
    events = dsh.parse_events(_run("final_only"))
    (result,) = _results(events)
    assert result["is_error"] is False
    assert result["result"] == "done\n"
    assert _blocks(events, "text") == [{"type": "text", "text": "done\n"}]
    assert result["usage"]["input_tokens"] == 50 and result["usage"]["output_tokens"] == 3
    assert events[-1]["type"] == "result"


def test_no_guard_readiness_proof_is_needed(dsh):
    """In the VM there is no guard patch, so no nonce line is ever printed (L-DSH0 section 7).
    Stderr without the marker must not turn the run into a guard failure."""
    (result,) = _results(dsh.parse_events(_run("success", stderr="dsh: booting\n")))
    assert result["is_error"] is False
    assert "guard" not in json.dumps(result).lower()


# --- the 401 error ---------------------------------------------------------------------


def test_the_auth_error_is_an_error_result_with_its_message(dsh):
    events = dsh.parse_events(_run("error", 1))
    (result,) = _results(events)
    assert events[-1] is result
    assert result["is_error"] is True
    assert result["subtype"] == "error"
    assert "AUTH: Authentication Fails (sentinel)" in result["error"]
    assert result["usage_unreported"] == USAGE_KEYS
    assert _blocks(events, "text") == []


def test_the_auth_error_classifies_as_the_host_translator_does(dsh, dsh_cfg):
    """Same classification as the host driver for the same stream (error_kind and refusal);
    whether "Authentication Fails" should count as auth is outside P4d (SPEC, left open)."""
    from subagent.providers.base import Session
    from subagent.providers.dsh import DSH_PROVIDER, DshTranslator

    translator = DshTranslator(Session(provider="dsh"))
    host = []
    for line in fixture_text("error.stdout.jsonl").splitlines():
        host.extend(translator.feed(json.loads(line)))
    host.append(translator.finish(1, ""))
    events = dsh.parse_events(_run("error", 1))
    assert events == host
    assert DSH_PROVIDER.refusal(dsh_cfg, events) == DSH_PROVIDER.refusal(dsh_cfg, host)


# --- broken streams --------------------------------------------------------------------


def test_the_result_event_is_last_and_single(dsh):
    for name, code in (("success", 0), ("error", 1), ("final_only", 0)):
        events = dsh.parse_events(_run(name, code))
        assert events[-1]["type"] == "result", name
        assert len(_results(events)) == 1, name


def test_a_success_stream_with_a_nonzero_exit_is_an_error(dsh):
    (result,) = _results(dsh.parse_events(_run("success", 3, stderr="error: late failure\n")))
    assert result["is_error"] is True
    assert "late failure" in result["error"]


def test_no_final_event_and_a_zero_exit_is_an_error(dsh):
    lines = fixture_text("success.stdout.jsonl").splitlines()
    cut = "\n".join(line for line in lines if '"type":"final"' not in line) + "\n"
    (result,) = _results(dsh.parse_events(_run(None, 0, stdout=cut)))
    assert result["is_error"] is True


def test_no_output_and_a_nonzero_exit_is_one_error_result(dsh):
    events = dsh.parse_events(_run(None, 137, stderr="Killed\n", stdout=""))
    (result,) = _results(events)
    assert result["is_error"] is True
    assert "137" in result["error"] or "Killed" in result["error"]


def test_a_timed_out_run_ends_in_an_error_result(dsh):
    lines = fixture_text("success.stdout.jsonl").splitlines()
    partial = "\n".join(lines[:5]) + "\n"
    events = dsh.parse_events(_run(None, None, stdout=partial, timed_out=True))
    results = _results(events)
    assert results and events[-1] is results[-1]
    assert all(r["is_error"] for r in results)


def test_a_timed_out_run_with_a_complete_stream_is_still_an_error(dsh):
    events = dsh.parse_events(_run("success", None, timed_out=True))
    assert events[-1]["type"] == "result" and events[-1]["is_error"] is True


def test_non_json_and_non_object_lines_are_skipped(dsh):
    noisy = ("dsh: starting\n[1, 2]\n\"text\"\n{not json\n42\n"
             + fixture_text("success.stdout.jsonl") + "trailing noise\n")
    (result,) = _results(dsh.parse_events(_run(None, 0, stdout=noisy)))
    assert result["is_error"] is False and result["result"] == "ok"
    assert result["usage"] == SUCCESS_USAGE


def test_events_are_plain_json_objects(dsh):
    for name, code in (("success", 0), ("error", 1), ("final_only", 0)):
        for event in dsh.parse_events(_run(name, code)):
            assert isinstance(event, dict)
            json.dumps(event)
