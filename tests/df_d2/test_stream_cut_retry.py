"""D2 (PMD-68): an agy run cut by "stream reading error: unexpected EOF" resumes itself.

Real Agent/Registry against a scripted fake `agy` (own script, not the shared fake). The
fake counts invocations in a state directory, records every argv, and plays one scenario
per invocation: "cut" (AGY_ERROR text, failed result), "cut_stderr" (no result event,
error only on stderr and exit 1), "ok", "plain" (ordinary failure), "quota", "bypass".
"""

from __future__ import annotations

import json
import sys
import textwrap
from pathlib import Path

import pytest

from subagent import runs
from subagent.runs import COMPLETED, FAILED, Agent, Registry
from tests.conftest import make_settings
from tests.r1a_agy._common import (
    PROVIDER,
    SEATBELT,
    can_nest_sandbox,
    make_agy_settings,
    make_home,
)

pytestmark = pytest.mark.skipif(
    sys.platform != "darwin", reason="antigravity runs only under macOS Seatbelt"
)

CUT_TEXT = (
    'There was a network issue connecting to the server, please try again. error: '
    'AGY_ERROR: {"short_error":"agent executor error: generating and executing: '
    'stream reading error: unexpected EOF"}'
)
TASK = "ORIGINAL_TASK_TEXT build the thing"
CONVERSATION = "conv-d2"
FAIL_USAGE = {"input_tokens": 100, "output_tokens": 10, "thinking_tokens": 0,
              "cache_read_tokens": 0, "total_tokens": 110}
OK_USAGE = {"input_tokens": 7, "output_tokens": 3, "thinking_tokens": 0,
            "cache_read_tokens": 0, "total_tokens": 10}

FAKE_BODY = '''\
import json, os, sys
if "--version" in sys.argv[1:]:
    print("1.2.12"); sys.exit(0)
STATE = %(state)r
SCENARIO = %(scenario)r
n = len(open(STATE + "/argv.jsonl").read().splitlines()) if os.path.exists(STATE + "/argv.jsonl") else 0
with open(STATE + "/argv.jsonl", "a") as f:
    f.write(json.dumps(sys.argv[1:]) + "\\n")
kind = SCENARIO[min(n, len(SCENARIO) - 1)]
def emit(ev):
    print(json.dumps(ev), flush=True)
emit({"event": "init", "conversation_id": %(conv)r, "init": {"model": "m"}})
def result(status, response, usage, error=None):
    r = {"conversation_id": %(conv)r, "status": status, "response": response,
         "num_turns": 1, "usage": usage}
    if error:
        r["error"] = error
    emit({"event": "result", "result": r})
if kind == "ok":
    result("SUCCESS", "all done", %(ok)r)
elif kind == "cut":
    result("FAILED", "", %(fail)r, %(cut)r)
    sys.exit(1)
elif kind == "cut_stderr":
    sys.stderr.write(%(cut)r)
    sys.exit(1)
elif kind == "plain":
    result("FAILED", "", %(fail)r, "agent executor error: tool crashed")
    sys.exit(1)
elif kind == "quota":
    result("FAILED", "", %(fail)r, "HTTP 429 quota exceeded for this account")
    sys.exit(1)
elif kind == "bypass":
    emit({"event": "step_update", "step_update": {
        "conversation_id": %(conv)r, "step_index": 1, "state": "ACTIVE",
        "step_type": "tool", "tool_name": "run_command",
        "tool_info": {"name": "run_command",
                      "parameters": {"CommandLine": "x", "BypassSandbox": True}}}})
    result("FAILED", "", %(fail)r, %(cut)r)
    sys.exit(1)
'''


def _write_fake(tmp_path: Path, scenario: list[str]) -> tuple[Path, Path]:
    state = tmp_path / "fakestate"
    state.mkdir(exist_ok=True)
    body = FAKE_BODY % {
        "state": str(state), "scenario": scenario, "conv": CONVERSATION,
        "ok": OK_USAGE, "fail": FAIL_USAGE, "cut": CUT_TEXT,
    }
    path = tmp_path / "bin" / "agy"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f"#!{sys.executable}\n{body}", encoding="utf-8")
    path.chmod(0o755)
    return path, state


def _drive(tmp_path, monkeypatch, scenario, *, retries=2, **extra):
    make_home(tmp_path, monkeypatch)
    nest = can_nest_sandbox()
    real_spawn = Agent._spawn

    def record(self, run, prompt, resume):
        proc = real_spawn(self, run, prompt, resume)
        if not nest and proc.argv[:2] == [SEATBELT, "-p"]:
            proc.argv = proc.argv[3:]
        return proc

    monkeypatch.setattr(Agent, "_spawn", record)
    binary, state = _write_fake(tmp_path, scenario)
    ws, _, settings = make_agy_settings(tmp_path, binary)
    # Settings are rebuilt with the new knobs (a bare setattr would hide a missing field).
    settings = make_settings(
        tmp_path, workspace=str(ws),
        providers={PROVIDER: {"driver": "antigravity", "vendor": "gemini",
                              "binary": str(binary), "experimental": True}},
        approval_socket=str(settings.approval_socket), supervisor="off", trace="off",
        stream_cut_retries=retries, stream_cut_backoff=0, **extra,
    )
    assert settings.stream_cut_retries == retries
    assert settings.stream_cut_backoff == 0
    reg = Registry(settings, start_reaper=False)
    try:
        agent = reg.create_agent("d2", ws, provider=PROVIDER)
        run = agent.submit(TASK, verification="true")
        assert run.done.wait(60), "run did not finish"
    finally:
        reg.shutdown()
    lines = (state / "argv.jsonl").read_text().splitlines() if (state / "argv.jsonl").exists() else []
    return run, [json.loads(line) for line in lines], settings


def _prompt(argv: list[str]) -> str:
    return argv[argv.index("-p") + 1]


def test_default_settings_values(tmp_path):
    settings = make_settings(tmp_path)
    assert settings.stream_cut_retries == 2
    assert settings.stream_cut_backoff == 5.0


@pytest.mark.parametrize("first", ["cut", "cut_stderr"])
def test_cut_then_success_resumes_session_with_continue_prompt(tmp_path, monkeypatch, first):
    run, argvs, _ = _drive(tmp_path, monkeypatch, [first, "ok"])
    assert len(argvs) == 2
    assert TASK in _prompt(argvs[0])
    assert "--conversation" not in argvs[0]
    second = argvs[1]
    assert second[second.index("--conversation") + 1] == CONVERSATION
    assert TASK not in _prompt(second)
    assert "continue" in _prompt(second).lower()
    assert run.state == COMPLETED
    assert not run.error


def test_cut_retry_usage_is_sum_of_both_attempts(tmp_path, monkeypatch):
    run, argvs, _ = _drive(tmp_path, monkeypatch, ["cut", "ok"])
    assert len(argvs) == 2
    # Failed attempt 100 in / 10 out, success 7 in / 3 out: both were billed.
    assert run.usage.input_tokens == 107
    assert run.usage.output_tokens == 13


def test_cut_retry_leaves_stream_cut_note(tmp_path, monkeypatch):
    run, argvs, _ = _drive(tmp_path, monkeypatch, ["cut", "cut", "ok"])
    assert len(argvs) == 3
    notes = [line for line in run.transcript if "stream cut" in line.lower()]
    assert len(notes) == 2


def test_exhausted_retries_report_honest_error(tmp_path, monkeypatch):
    run, argvs, _ = _drive(tmp_path, monkeypatch, ["cut"], retries=2)
    assert len(argvs) == 3  # stream_cut_retries + 1
    assert run.state == FAILED
    assert "unexpected EOF" in (run.error or "")


def test_retries_setting_zero_means_no_retry(tmp_path, monkeypatch):
    run, argvs, _ = _drive(tmp_path, monkeypatch, ["cut", "ok"], retries=0)
    assert len(argvs) == 1
    assert run.state == FAILED


def test_ordinary_error_is_not_retried(tmp_path, monkeypatch):
    run, argvs, _ = _drive(tmp_path, monkeypatch, ["plain", "ok"])
    assert len(argvs) == 1
    assert run.state == FAILED


def test_quota_refusal_is_not_retried(tmp_path, monkeypatch):
    run, argvs, _ = _drive(tmp_path, monkeypatch, ["quota", "ok"])
    assert len(argvs) == 1
    assert run.state == FAILED


def test_sandbox_bypass_kill_is_not_retried_even_with_cut_text(tmp_path, monkeypatch):
    run, argvs, _ = _drive(tmp_path, monkeypatch, ["bypass", "ok"])
    assert len(argvs) == 1
    assert run.state == FAILED


def test_claude_driver_with_same_text_is_not_retried(tmp_path, monkeypatch):
    from tests.test_rate_limit import _scripted_spawn
    from tests.test_runs import _wait

    events = [
        {"type": "system", "subtype": "init", "session_id": "sess-c"},
        {"type": "result", "is_error": True, "result": "", "error": CUT_TEXT,
         "session_id": "sess-c"},
    ]
    spawn, spawned = _scripted_spawn([events, [{"type": "result", "is_error": False,
                                               "result": "done", "session_id": "sess-c"}]])
    monkeypatch.setattr("subagent.providers.claude._spawn_claude", spawn)
    settings = make_settings(tmp_path, stream_cut_retries=2, stream_cut_backoff=0)
    reg = Registry(settings, start_reaper=False)
    try:
        agent = reg.create_agent("t", tmp_path, "glm-5.3[1m]")
        run = _wait(agent.submit("do", verification="true"))
        assert run.state == FAILED
        assert len(spawned) == 1
    finally:
        reg.shutdown()
