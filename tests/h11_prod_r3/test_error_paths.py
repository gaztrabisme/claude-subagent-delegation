"""Error text, native snapshots, repr and non-string results (claude, dsh and a native driver).

Native outcomes exist only for service-style drivers (claude and dsh have no `native_outcome` capability), so
the native tests use a fake native driver through the real Registry and RegistryDispatcher; the non-native
`is_error` tests run claude and dsh. Every test asserts the key was in what the child/service emitted and that
the run actually reached the state under test before asserting absence."""

from __future__ import annotations

import json
from collections import deque

from subagent.runs import WORKING

from ..h11_prod._helpers import request, run_task
from ._helpers import FRAGMENT, KEYS, NATIVE_KEY, NativeRig, all_surfaces, leaks


def _assert_clean(surfaces: dict[str, str], key: str, skip: tuple[str, ...] = ()) -> None:
    bad = {n: leaks(b, key) for n, b in surfaces.items() if n not in skip and leaks(b, key)}
    assert not bad, f"the key reached: {bad}"


# ---- 2 and 6. native error, error_detail, native_outcome and the fields copied into summary/detail -----------


def _native_failed(key: str):
    return {
        "state": "failed", "phase": "done", "finish_reason": "service_error",
        "error": f"service rejected key {key}", "error_detail": f"trace: Authorization {key} refused",
        "human_action": f"re-enter {key}", "plan_id": "plan-9", "extra": {"note": f"token {key}", "n": 3},
        "result": f"partial output {key}", "needs_human": False, "other_field": f"misc {key}"}


def test_native_error_and_error_detail_are_redacted_in_the_run_detail_and_task_outcome(
        tmp_path, monkeypatch):
    rig = NativeRig(tmp_path, monkeypatch)
    try:
        snapshot = _native_failed(rig.key)
        assert all(rig.key in str(snapshot[k]) for k in ("error", "error_detail"))
        from ._helpers import native_outcome

        rig.driver.results = deque([native_outcome(**snapshot)])
        outcome, run = rig.dispatch()
        assert rig.driver.spawned.is_set() and run is not None, "the native provider did not run"
        assert run.state == "failed" and run.error and run.error_detail, "no native error was recorded"
        assert "service rejected key" in run.error and "[REDACTED]" in run.error
        assert "[REDACTED]" in run.error_detail
        detail = run.detail()
        assert "[REDACTED]" in detail["error"] and "[REDACTED]" in detail["error_detail"]
        assert outcome.error and "service rejected key" in outcome.error
        _assert_clean(all_surfaces(run, outcome), rig.key)
    finally:
        rig.close()


def test_native_error_is_redacted_while_the_run_is_still_working(tmp_path, monkeypatch):
    """A human-wait snapshot keeps the run WORKING: nothing has finished it yet, so only the source
    redaction (not a finish-time pass) can protect `error`, `error_detail` and the copied fields."""
    from ._helpers import native_outcome

    rig = NativeRig(tmp_path, monkeypatch)
    try:
        snapshot = {"phase": "awaiting_human", "needs_human": True, "error": f"warn {rig.key}",
                        "error_detail": f"detail {rig.key}", "human_action": f"approve with {rig.key}",
                        "plan_id": "plan-9", "extra": {"note": f"token {rig.key}"}, "other_field": rig.key}
        rig.driver.results = deque([native_outcome(WORKING, **snapshot)])
        run = rig.start()
        assert rig.driver.polled.wait(5), "the run never reached the service-poll wait"
        assert run.state == WORKING and not run.done.is_set(), "the run is not in flight"
        assert run.error and "warn" in run.error and run.native_outcome["phase"] == "awaiting_human"
        assert run.needs_human
        surfaces = all_surfaces(run)
        assert "[REDACTED]" in surfaces["run.error"]
        _assert_clean(surfaces, rig.key)
        summary = run.summary()
        assert "approve with" in str(summary.get("human_action"))
        assert "token" in json.dumps(summary.get("extra"))
        assert not leaks(json.dumps(summary), rig.key)
        assert not leaks(json.dumps(run.detail()), rig.key)
    finally:
        rig.close()


def test_native_outcome_and_its_copied_fields_are_redacted(tmp_path, monkeypatch):
    from ._helpers import native_outcome

    rig = NativeRig(tmp_path, monkeypatch)
    try:
        snapshot = _native_failed(rig.key)
        rig.driver.results = deque([native_outcome(**snapshot)])
        outcome, run = rig.dispatch()
        assert rig.driver.spawned.is_set() and run is not None
        stored = run.native_outcome
        assert stored["plan_id"] == "plan-9" and stored["extra"]["n"] == 3, "non-secret fields were lost"
        for field in ("human_action", "extra", "other_field", "error", "result"):
            assert field in stored, field
        assert "[REDACTED]" in json.dumps(stored)
        assert not leaks(json.dumps(stored), rig.key), "native_outcome holds the key"
        for name, blob in (("summary", json.dumps(run.summary())), ("detail", json.dumps(run.detail()))):
            assert "re-enter" in blob and not leaks(blob, rig.key), name
        assert not leaks(json.dumps(outcome.as_dict(), default=str), rig.key)
    finally:
        rig.close()


# ---- 7. a non-string native result ----------------------------------------------------------------------------


def test_a_non_string_native_result_does_not_raise_and_is_redacted(tmp_path, monkeypatch):
    from ._helpers import native_outcome

    rig = NativeRig(tmp_path, monkeypatch)
    try:
        rig.driver.results = deque([native_outcome(result={"answer": rig.key, "n": 7})])
        outcome, run = rig.dispatch()
        assert rig.driver.spawned.is_set() and run is not None
        assert outcome.status == "completed" and outcome.error is None, outcome
        assert run.error is None
        assert "answer" in outcome.result_text and "[REDACTED]" in outcome.result_text
        _assert_clean(all_surfaces(run, outcome), rig.key)
    finally:
        rig.close()


def test_other_non_string_native_results_do_not_raise(tmp_path, monkeypatch):
    from ._helpers import native_outcome

    for index, value in enumerate((12345, ["a", "b"], 3.5, True)):
        sub = tmp_path / f"n{index}"
        sub.mkdir()
        rig = NativeRig(sub, monkeypatch)
        try:
            rig.driver.results = deque([native_outcome(result=value)])
            outcome, run = rig.dispatch()
            assert rig.driver.spawned.is_set() and run is not None
            assert outcome.status == "completed" and outcome.error is None, (value, outcome)
            assert outcome.result_text == str(value)
        finally:
            rig.close()


# ---- 5. repr(run) ---------------------------------------------------------------------------------------------


def test_repr_of_a_run_holds_no_key_literal_or_environment_value(tmp_path, monkeypatch, driver):
    from ..h11_prod_r2._helpers import Rig

    literal = "h11r3-literal-key-3c4d5e6f7a8b9c0d"
    rig = Rig(tmp_path, monkeypatch, driver, final="done", note=f"using {literal}",
              provider_patch={"api_key": literal})
    try:
        outcome = rig.run()
        assert rig.child_calls() >= 1 and outcome.status == "completed"
        configured = getattr(rig.settings.leaked_keys, "literals", ())
        assert literal in configured, "the literal key is not in the redaction set: the check is vacuous"
        text = repr(rig.run_obj)
        assert text.startswith("Run(") and rig.run_obj.run_id in text
        assert literal not in text and rig.key not in text
        for secret in configured:
            assert secret not in text, "repr(run) prints a configured literal key"
        assert not leaks(repr(rig.run_obj), rig.key)
    finally:
        rig.close()


# ---- 3. non-native is_error text -------------------------------------------------------------------------------


class _ErrorProc:
    """A claude-driver child whose result event is an error quoting the key."""

    def __init__(self, key):
        self.key = key
        self.argv, self.env = [], {}

    def events(self):
        yield {"type": "system", "subtype": "init", "session_id": "sess-e"}
        yield {"type": "result", "subtype": "error", "is_error": True,
               "result": f"result text {self.key}", "error": f"upstream rejected {self.key}",
               "error_kind": "cli_error", "session_id": "sess-e", "num_turns": 1}

    def kill(self):
        pass


def test_claude_is_error_text_is_redacted_in_run_error_detail_and_task_outcome(tmp_path, monkeypatch):
    """Redaction happens where the error is stored (`_ingest`), not only when the run finishes: the run is
    read at the entry of `Agent._finish`, after the error was ingested and before any finish-time pass."""
    from subagent.runs import Agent

    from ..h11_prod._helpers import build, claude_provider

    key = KEYS["claude"]
    monkeypatch.setenv("GLM_API_KEY", key)
    ws = tmp_path / "ws"
    ws.mkdir()
    live: list[dict] = []
    real_finish = Agent._finish

    def finish(self, run, *args, **kwargs):
        if not live:
            live.append({"error": run.error, "detail": json.dumps(run.detail(), default=str),
                         "summary": json.dumps(run.summary(), default=str)})
        return real_finish(self, run, *args, **kwargs)

    monkeypatch.setattr(Agent, "_finish", finish)
    monkeypatch.setattr("subagent.providers.claude._spawn_claude",
                        lambda argv, env, cwd: _ErrorProc(key))
    _s, registry, dispatcher = build(tmp_path, {"glm": claude_provider("glm")})
    try:
        outcome = run_task(dispatcher, request(ws, "glm"))
        run = registry.find_run(outcome.run_id)
        assert outcome.status == "failed", outcome
        assert "upstream rejected" in (outcome.error or ""), "the error text did not reach the outcome"
        assert live, "the pre-finish snapshot was never taken"
        assert live[0]["error"] and "upstream rejected" in live[0]["error"]
        assert not leaks(live[0]["error"], key), "run.error held the key before the run finished"
        assert not leaks(live[0]["detail"], key), "detail() held the key before the run finished"
        assert not leaks(live[0]["summary"], key)
        surfaces = all_surfaces(run, outcome)
        assert "[REDACTED]" in surfaces["run.error"] and "[REDACTED]" in surfaces["TaskOutcome"]
        _assert_clean(surfaces, key)
    finally:
        registry.shutdown()


def test_dsh_error_text_is_redacted_in_run_error_detail_and_task_outcome(tmp_path, monkeypatch):
    from ..h11_prod_r2._helpers import Rig

    key = KEYS["dsh"]
    rig = Rig(tmp_path, monkeypatch, "dsh", final="x")
    try:
        monkeypatch.setenv("FAKE_DSH_FIXTURE", "")
        monkeypatch.setenv("FAKE_DSH_EXIT", "1")
        stderr = f"fatal: rejected credential {key}"
        monkeypatch.setenv("FAKE_DSH_STDERR", stderr)
        outcome = rig.run()
        assert rig.child_calls() >= 1 and key in stderr
        assert outcome.status == "failed" and "rejected credential" in (outcome.error or ""), outcome
        run = rig.run_obj
        assert run.error and "rejected credential" in run.error
        surfaces = all_surfaces(run, outcome)
        assert "[REDACTED]" in surfaces["run.error"] and "[REDACTED]" in surfaces["TaskOutcome"]
        _assert_clean(surfaces, key)
    finally:
        rig.close()


def test_the_native_key_constant_is_long_enough_to_be_a_real_check():
    assert len(NATIVE_KEY) > 2 * FRAGMENT
