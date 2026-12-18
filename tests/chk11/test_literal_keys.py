"""CHK11 items a, b, c: which provider key values feed redaction.

a. A literal `api_key` shorter than 12 characters is a placeholder: not in the redaction set, and a native
   run's summary() and detail() keep text such as "local", "localhost" and {"local": true} intact.
b. A literal of 12 or more characters is redacted on every surface H11 covers (summary, detail, repr,
   Run.error, TaskOutcome).
c. A key read from an environment variable is redacted as before at any length from secrets.MIN_SECRET up.
"""

from __future__ import annotations

import json

import pytest

from subagent import secrets
from subagent.secrets import redact_secrets

from ..conftest import make_settings
from ._helpers import (
    LONG_LITERAL_LENGTHS,
    PLACEHOLDERS,
    ChkRig,
    fake_value,
    native_outcome,
)


def _literals(settings) -> tuple[str, ...]:
    return tuple(getattr(settings.leaked_keys, "literals", ()))


# ---- a. placeholders -------------------------------------------------------------------------------------


def test_default_test_config_local_placeholder_is_not_in_the_redaction_set(tmp_path):
    """tests/conftest.py's gpubox provider says `api_key = "local"`; that value must not feed redaction."""
    settings = make_settings(tmp_path)
    assert any(c.api_key_default == "local" for c in settings.providers.values()), \
        "precondition: the default test providers carry the literal 'local'"
    assert "local" not in _literals(settings)
    assert "local" not in tuple(settings.leaked_keys)
    text = 'endpoint local at http://localhost:8000 {"local": true} locally'
    assert redact_secrets(text, settings.leaked_keys) == text


@pytest.mark.parametrize("placeholder", PLACEHOLDERS)
def test_short_literal_is_a_placeholder_and_not_redacted(tmp_path, monkeypatch, placeholder):
    assert len(placeholder) < 12
    rig = ChkRig(tmp_path, monkeypatch, literal=placeholder)
    try:
        assert rig.settings.providers["glm"].api_key_default == placeholder, "precondition"
        assert placeholder not in _literals(rig.settings)
        text = f"use {placeholder}, then {placeholder}host:8000; {placeholder}."
        assert redact_secrets(text, rig.settings.leaked_keys) == text
    finally:
        rig.close()


@pytest.mark.parametrize("placeholder", PLACEHOLDERS)
def test_native_run_keeps_placeholder_text_in_summary_and_detail(tmp_path, monkeypatch, placeholder):
    rig = ChkRig(tmp_path, monkeypatch, literal=placeholder)
    try:
        extra = {"profile": "test-profile", "hops": [{"endpoint": placeholder}],
                 "url": f"http://{placeholder}host:8000", "flags": {placeholder: True}}
        snapshot = native_outcome("completed_unverified", finish_reason="check_not_run",
                                  verification={"passed": False, "exit_code": None,
                                                "output_tail": f"ran on {placeholder}"},
                                  extra=extra, human_action=f"check {placeholder}host",
                                  plan_id=f"plan-{placeholder}")
        run = rig.run_native(snapshot, prompt=f"work on {placeholder}host")
        detail, summary = run.detail(), run.summary()
        assert detail["extra"] == extra
        assert detail["human_action"] == f"check {placeholder}host"
        assert detail["plan_id"] == f"plan-{placeholder}"
        assert detail["verification"]["output_tail"] == f"ran on {placeholder}"
        assert summary["extra"] == extra
        assert summary["human_action"] == f"check {placeholder}host"
        assert summary["plan_id"] == f"plan-{placeholder}"
        assert f"{placeholder}host" in summary["task"]
        for blob in (json.dumps(detail, default=str), json.dumps(summary, default=str)):
            assert "[REDACTED]" not in blob
    finally:
        rig.close()


def test_native_run_keeps_local_localhost_and_local_true(tmp_path, monkeypatch):
    """The exact shapes from the finish-line failure: {"endpoint": "local"}, localhost, "local": true."""
    rig = ChkRig(tmp_path, monkeypatch, literal="local")
    try:
        extra = {"profile": "test-profile", "hops": [{"endpoint": "local"}],
                 "base_url": "http://localhost:8000", "local": True}
        run = rig.run_native(native_outcome("completed_unverified", finish_reason="check_not_run",
                                            verification={"passed": False, "exit_code": None,
                                                          "output_tail": "unrun"},
                                            extra=extra), prompt="run on localhost")
        for view in (run.detail(), run.summary()):
            assert view["extra"] == extra
            blob = json.dumps(view, default=str)
            assert '"endpoint": "local"' in blob and "http://localhost:8000" in blob
            assert '"local": true' in blob
    finally:
        rig.close()


# ---- b. a real-looking literal stays redacted ------------------------------------------------------------


@pytest.mark.parametrize("length", LONG_LITERAL_LENGTHS)
def test_long_literal_is_in_the_redaction_set(tmp_path, monkeypatch, length):
    literal = fake_value(length, "chk11lit")
    rig = ChkRig(tmp_path, monkeypatch, literal=literal)
    try:
        assert literal in _literals(rig.settings)
        assert literal not in redact_secrets(f"key={literal};", rig.settings.leaked_keys)
    finally:
        rig.close()


# ---- c. environment keys: unchanged ----------------------------------------------------------------------


def _env_lengths() -> tuple[int, ...]:
    low = secrets.MIN_SECRET
    return tuple(sorted({low, low + 1, 11, 12, 30}))


@pytest.mark.parametrize("length", _env_lengths())
def test_env_key_is_in_the_redaction_set_at_any_length_from_the_minimum(tmp_path, monkeypatch, length):
    key = fake_value(length, "Qz") if length >= 8 else "Qz7#Wv9%"[:length]
    rig = ChkRig(tmp_path, monkeypatch, env_key=key)
    try:
        assert "GLM_API_KEY" in tuple(rig.settings.leaked_keys)
        redacted = redact_secrets(f"key=<{key}>", rig.settings.leaked_keys)
        assert key not in redacted and "[REDACTED]" in redacted
    finally:
        rig.close()
