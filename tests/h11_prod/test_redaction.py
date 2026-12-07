"""A provider key value in a child's output must not reach TaskOutcome text or the trace (claude and dsh).

The dsh path includes the api_key_env -> DEEPSEEK_API_KEY mapping: the key the child received is the key
the redactor must know. Each test first asserts the child ran, so a clean output cannot be a missing one."""

from __future__ import annotations

import json

import pytest

from ._helpers import Rig, claude_provider, patch_spawns, read_calls, trace_text

KEYED = ["claude", "dsh"]


def _outcome_text(outcome) -> str:
    return json.dumps(outcome.as_dict(), default=str)


@pytest.fixture(params=KEYED)
def keyed_driver(request):
    return request.param


def test_the_key_in_the_childs_final_text_is_redacted_in_the_outcome(
        tmp_path, monkeypatch, keyed_driver):
    key = {"claude": "h11-glm-key-1a2b3c4d5e6f", "dsh": "h11-deepseek-key-1a2b3c4d5e6f"}[keyed_driver]
    rig = Rig(tmp_path, monkeypatch, keyed_driver, text=f"the key is {key} ok")
    try:
        outcome = rig.run()
        spawns = rig.spawns()
    finally:
        rig.close()
    assert len(spawns) == 1, "no child was spawned"
    assert outcome.status == "completed", outcome
    assert "the key is" in outcome.result_text, "the child's text did not reach the outcome"
    assert key not in _outcome_text(outcome), "the provider key reached TaskOutcome"
    assert key not in outcome.result_text


def test_the_key_in_a_failing_childs_error_is_redacted_in_the_outcome(
        tmp_path, monkeypatch, keyed_driver):
    key = {"claude": "h11-glm-key-1a2b3c4d5e6f", "dsh": "h11-deepseek-key-1a2b3c4d5e6f"}[keyed_driver]
    if keyed_driver == "claude":
        rig = Rig(tmp_path, monkeypatch, "claude")
        spawned: list = []

        class Boom:
            def __init__(self, argv, env, cwd):
                self.argv, self.env, self.cwd = argv, env, cwd

            def events(self):
                spawned.append(self)
                raise RuntimeError(f"upstream rejected key {key}")
                yield  # pragma: no cover

            def kill(self):
                pass

        monkeypatch.setattr("subagent.providers.claude._spawn_claude", Boom)
        count = lambda: len(spawned)  # noqa: E731
    else:
        rig = Rig(tmp_path, monkeypatch, "dsh", dsh_exit=1)
        monkeypatch.setenv("FAKE_DSH_FIXTURE", "")
        monkeypatch.setenv("FAKE_DSH_STDERR", f"fatal: rejected credential {key}")
        count = lambda: len(read_calls(rig.record))  # noqa: E731
    try:
        outcome = rig.run()
        started = count()
    finally:
        rig.close()
    assert started >= 1, "no child was started"
    assert outcome.status == "failed", outcome
    assert outcome.error, "a failing child left no error text"
    assert key not in _outcome_text(outcome), "the provider key reached TaskOutcome"


def test_the_key_never_reaches_the_trace(tmp_path, monkeypatch, keyed_driver):
    key = {"claude": "h11-glm-key-1a2b3c4d5e6f", "dsh": "h11-deepseek-key-1a2b3c4d5e6f"}[keyed_driver]
    rig = Rig(tmp_path, monkeypatch, keyed_driver, text=f"leak {key} end")
    try:
        outcome = rig.run()
        spawns = rig.spawns()
    finally:
        rig.close()
    assert len(spawns) == 1 and outcome.status == "completed"
    text = trace_text(tmp_path)
    assert '"kind": "run"' in text, "the run was not traced: an empty trace proves nothing"
    assert key not in text


def test_the_key_a_dsh_child_received_is_the_one_the_redactor_knows(tmp_path, monkeypatch):
    """dsh maps the provider's api_key_env onto DEEPSEEK_API_KEY: what the child holds is redactable."""
    rig = Rig(tmp_path, monkeypatch, "dsh")
    try:
        rig.run()
        spawns = rig.spawns()
        assert len(spawns) == 1, "no child was spawned"
        received = spawns[0]["env"]["DEEPSEEK_API_KEY"]
        assert received == "h11-deepseek-key-1a2b3c4d5e6f"
        from subagent.secrets import redact_secrets

        assert received not in redact_secrets(f"x {received} y", rig.settings.leaked_keys)
    finally:
        rig.close()


def test_a_literal_api_key_in_config_is_redacted_too(tmp_path, monkeypatch):
    """`api_key = "..."` in the provider table (no environment variable) is a redaction literal."""
    ws = tmp_path / "ws"
    ws.mkdir()
    literal = "h11-literal-key-77aa88bb99cc"
    spawned = patch_spawns(monkeypatch, f"echo {literal}")
    from ._helpers import build, request, run_task

    provider = claude_provider("glm", "H11_UNSET_KEY_ENV", api_key=literal)
    _s, registry, dispatcher = build(tmp_path, {"glm": provider})
    try:
        outcome = run_task(dispatcher, request(ws, "glm"))
    finally:
        registry.shutdown()
    assert len(spawned) == 1 and outcome.status == "completed"
    assert literal not in _outcome_text(outcome)
    assert literal not in trace_text(tmp_path)
