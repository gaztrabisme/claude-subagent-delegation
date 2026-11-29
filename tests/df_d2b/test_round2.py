"""D2 round 2: stream-cut retry keeps follow-up text on resumed turns; fresh turns unchanged.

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
if kind != "cut_early":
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
elif kind in ("cut_stderr", "cut_early"):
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


def _drive(tmp_path, monkeypatch, scenario, *, followup=None, retries=2):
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
    settings = make_settings(
        tmp_path, workspace=str(ws),
        providers={PROVIDER: {"driver": "antigravity", "vendor": "gemini",
                              "binary": str(binary), "experimental": True}},
        approval_socket=str(settings.approval_socket), supervisor="off", trace="off",
        stream_cut_retries=retries, stream_cut_backoff=0,
    )
    reg = Registry(settings, start_reaper=False)
    try:
        agent = reg.create_agent("d2b", ws, provider=PROVIDER)
        run = agent.submit(TASK, verification="true")
        assert run.done.wait(60), "run did not finish"
        if followup is not None:
            assert run.state == COMPLETED
            run = agent.follow_up(followup, verification="true", distill=False)
            assert run.done.wait(60), "follow-up did not finish"
    finally:
        reg.shutdown()
    lines = (state / "argv.jsonl").read_text().splitlines()
    return run, [json.loads(line) for line in lines]


def _prompt(argv):
    return argv[argv.index("-p") + 1]


FOLLOW = "FOLLOWUP_TEXT now also add the docs"


def test_cut_follow_up_retry_keeps_follow_up_text_and_continue(tmp_path, monkeypatch):
    run, argvs = _drive(tmp_path, monkeypatch, ["ok", "cut", "ok"], followup=FOLLOW)
    assert len(argvs) == 3
    assert FOLLOW in _prompt(argvs[1])  # first follow-up attempt
    retry = argvs[2]
    assert retry[retry.index("--conversation") + 1] == CONVERSATION
    assert FOLLOW in _prompt(retry)
    assert "continue" in _prompt(retry).lower()
    assert run.state == COMPLETED


def test_cut_fresh_turn_retry_continue_without_original_task(tmp_path, monkeypatch):
    run, argvs = _drive(tmp_path, monkeypatch, ["cut", "ok"])
    assert len(argvs) == 2
    assert "continue" in _prompt(argvs[1]).lower()
    assert TASK not in _prompt(argvs[1])
    assert run.state == COMPLETED


def test_cut_before_any_session_id_keeps_original_prompt(tmp_path, monkeypatch):
    run, argvs = _drive(tmp_path, monkeypatch, ["cut_early", "ok"])
    assert len(argvs) == 2
    assert TASK in _prompt(argvs[1])
    assert "--conversation" not in argvs[1]
    assert run.state == COMPLETED


def test_cut_before_session_id_still_counts_toward_retry_limit(tmp_path, monkeypatch):
    run, argvs = _drive(tmp_path, monkeypatch, ["cut_early"], retries=2)
    assert len(argvs) == 3
    assert all(TASK in _prompt(a) for a in argvs)
    assert run.state == FAILED


# (4) rate_limited then cut then success: skipped. The antigravity driver never
# sets error_kind "rate_limited" (it maps 429 to a non-retried quota refusal), so
# the rate-limit counter cannot be driven through the agy fake.
