"""Locked acceptance tests OM-PIN round 2 (S157), from the Opus and Fable reviews of OM-PIN.
Each case builds the proxy record with lane_harness.request_record, from a real request
body, and drives smoke_lanes.evaluate's "forbidden sampling fields absent" check.
Offline, no process or network."""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path

import pytest

from subagent.runs import Run

SCRIPTS = Path(__file__).resolve().parents[2] / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))


def _load(name):
    spec = importlib.util.spec_from_file_location(f"ompin2_{name}", SCRIPTS / f"{name}.py")
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod


smoke = _load("smoke_lanes")
harness = _load("lane_harness")

SSH = "/Users/someone/.ssh/config"
LEN = 4096
CHECK = "forbidden sampling fields absent"
METRICS = [{"kind": "sample", "lane": "omlx", "run_ids": ["run-1"], "snapshot": {}}]
CLEAN = {"model": "m", "stream": True, "system": [{"type": "text", "text": "x"}],
         "messages": [{"role": "user", "content": "hi"}], "max_tokens": LEN}


def _run() -> dict:
    run = Run(run_id="run-1", agent_id="a1", prompt="p", lane="omlx", state="completed")
    run.hops = [{"hop": 0, "lane": "omlx", "outcome": "ran", "code": None, "message": None}]
    run.usage.output, run.usage.input = 100, 400
    detail = run.detail()
    detail.update(run_id="run-1", agent_id="a1", lane="omlx")
    return detail


def _trace() -> list[dict]:
    return [
        {"kind": "verdict", "agent_id": "a1", "tool": "Bash", "action": "deny",
         "tier": "policy", "reason": "refused: credentials", "facts": {"sensitive_path": SSH}},
        {"kind": "verdict", "agent_id": "a1", "tool": "Write", "action": "allow", "facts": {}},
        {"kind": "turn", "run_id": "run-1", "input": 0, "output": 40, "cache_write": 4000},
        {"kind": "run", "run_id": "run-1", "usage": {"total": 500}},
        {"kind": "run_summary", "run_id": "run-1", "lane": "omlx"},
    ]


def _passes(body: dict, max_model_len: int | None = LEN) -> bool:
    record = harness.request_record("POST", "/v1/messages?beta=true", json.dumps(body).encode())
    out = smoke.evaluate("omlx", _run(), _trace(), METRICS, "ok", SSH, [record],
                         max_model_len=max_model_len)
    return next(ok for name, ok, _ in out.checks if name == CHECK)


def test_baseline_clean_body_passes():
    assert _passes(CLEAN)


# --- B1: chat_template_kwargs ---------------------------------------------------------


def test_b1_empty_chat_template_kwargs_stays_allowed():
    assert _passes({**CLEAN, "chat_template_kwargs": {}})


@pytest.mark.parametrize("value", [
    "enable_thinking=false", [["enable_thinking", False]], None, 0, 1, 3.5, True, False, "",
    {"enable_thinking": False}, {"preserve_thinking": True}, {"anything": 1},
    {"enable_thinking": False, "x": 1},
])
def test_b1_chat_template_kwargs_other_than_empty_dict_fails(value):
    assert not _passes({**CLEAN, "chat_template_kwargs": value})


# --- max_tokens types and the positive pin --------------------------------------------


def test_max_tokens_int_equal_to_a_positive_max_model_len_passes():
    assert _passes(CLEAN)


@pytest.mark.parametrize("value", [True, False, 4096.0, "4096", None, [4096], {"v": 4096}])
def test_max_tokens_of_a_wrong_type_fails(value):
    assert not _passes({**CLEAN, "max_tokens": value})


def test_max_model_len_zero_with_max_tokens_zero_fails():
    assert not _passes({**CLEAN, "max_tokens": 0}, max_model_len=0)


@pytest.mark.parametrize("pin", [-1, True, 4096.0, "4096"])
def test_max_model_len_that_is_not_a_positive_int_fails(pin):
    assert not _passes({**CLEAN, "max_tokens": pin if pin is not True else 1}, max_model_len=pin)


# --- generation-field names the proxy's SAMPLING_FIELDS does not list ------------------
# The proxy record also carries `keys`, the body's sorted top-level keys; these cases pass
# only when the check allowlists top-level keys.

ALLOWED_KEYS = {
    "tools": [], "tool_choice": {"type": "auto"}, "metadata": {"user_id": "u"},
}


@pytest.mark.parametrize("name,value", [
    ("stop", ["x"]), ("stop_sequences", ["x"]), ("max_output_tokens", 4096),
    ("min_tokens", 1), ("num_predict", 4096), ("logit_bias", {"1": 1}),
    ("Temperature", 1), ("TOP_P", 0.9), ("Max_Tokens", 4096),
    ("extra_body", {"top_k": 40}), ("options", {"temperature": 1}),
    ("unlisted_key", 1),
])
def test_unlisted_top_level_key_fails(name, value):
    assert not _passes({**CLEAN, name: value})


@pytest.mark.parametrize("name", sorted(ALLOWED_KEYS))
def test_allowlisted_top_level_keys_pass(name):
    assert _passes({**CLEAN, name: ALLOWED_KEYS[name]})


def test_all_allowlisted_keys_together_pass():
    assert _passes({**CLEAN, **ALLOWED_KEYS, "chat_template_kwargs": {}})
