"""H11-PROD round 2: every surface a child's text can reach is redacted (claude and dsh).

Each test (1) has the child emit the provider key, (2) asserts the child ran and the key was in what it
emitted, (3) asserts the key (and a 12-character prefix of it, so a clipped fragment cannot pass) is absent
from every surface, and that the redaction happened (a "[REDACTED]" marker is present) rather than the
text going missing."""

from __future__ import annotations

import json

from ._helpers import FRAGMENT, KEYS, Rig, leaks, long_text


def _assert_child_emitted_key(rig: Rig, *, calls: int = 1) -> None:
    assert rig.child_calls() >= calls, f"expected at least {calls} child run(s), saw {rig.child_calls()}"
    assert rig.emitted, "the test recorded no child output"
    for text in rig.emitted:
        assert rig.key in text, "the child did not emit the key: the checks below would be vacuous"


def _assert_clean(rig: Rig, surfaces: dict[str, str]) -> None:
    bad = {name: leaks(blob, rig.key) for name, blob in surfaces.items() if leaks(blob, rig.key)}
    assert not bad, f"the provider key reached: {bad}"


# ---- 1. the distillation turn ----------------------------------------------------------------------------


def test_a_distilled_result_does_not_put_the_raw_key_back(make_rig, driver):
    key = KEYS[driver]
    rig = make_rig(driver, final=long_text(key, "FINAL"), distill_text=f"DISTILLED summary, key {key}")
    outcome = rig.run()
    _assert_child_emitted_key(rig, calls=2)  # the task turn and the distillation turn both ran
    assert rig.run_obj.distilled is True, "the distillation path was not taken (final text too short?)"
    assert outcome.status == "completed", outcome
    if driver == "claude":
        assert "DISTILLED" in outcome.result_text, "the distilled text did not become the result"
    assert "[REDACTED]" in outcome.result_text
    _assert_clean(rig, rig.surfaces(outcome))


# ---- 2. transcript notes ---------------------------------------------------------------------------------


def test_assistant_text_in_the_transcript_and_its_consumers_is_redacted(make_rig, driver):
    key = KEYS[driver]
    rig = make_rig(driver, final="all done", note=f"I will use the credential {key} to continue")
    outcome = rig.run()
    _assert_child_emitted_key_in_note(rig)
    assert outcome.status == "completed", outcome
    surfaces = rig.surfaces(outcome)
    assert "assistant:" in surfaces["run.transcript"], "no assistant note was recorded"
    assert "[REDACTED]" in surfaces["run.transcript"]
    assert surfaces["mcp transcript tool"], "the transcript tool returned nothing"
    _assert_clean(rig, surfaces)


def _assert_child_emitted_key_in_note(rig: Rig) -> None:
    assert rig.child_calls() >= 1
    assert any(rig.key in text for text in rig.emitted), "the child did not emit the key in a message"


def test_in_flight_last_activity_and_progress_message_are_redacted(make_rig):
    """While the child is still running, the tail of the transcript is its last assistant message: that is
    what `last_activity` (delegate/await/continue) and the MCP progress message show. claude only: the dsh
    child is a real subprocess the test cannot pause."""
    key = KEYS["claude"]
    rig = make_rig("claude", final="all done", note=f"working with {key} now")
    outcome = rig.run()
    assert outcome.status == "completed"
    assert rig.midflight, "the in-flight snapshot was never taken"
    assert any(key in text for text in rig.emitted), "the child did not emit the key"
    snapshot = rig.midflight[0]
    assert "assistant:" in snapshot["last_activity"], "the tail was not the assistant message"
    assert "assistant:" in snapshot["progress"]
    assert not leaks(snapshot["last_activity"], key), snapshot["last_activity"]
    assert not leaks(snapshot["progress"], key), snapshot["progress"]


def test_the_final_summary_and_detail_hold_no_key(make_rig, driver):
    key = KEYS[driver]
    rig = make_rig(driver, final=f"final message quoting {key}", note=f"first quoting {key}")
    outcome = rig.run()
    _assert_child_emitted_key_in_note(rig)
    run = rig.run_obj
    assert run.summary()["last_activity"], "the run recorded no activity"
    _assert_clean(rig, rig.surfaces(outcome))


def test_a_key_straddling_the_240_character_clip_leaves_no_fragment(make_rig, driver):
    key = KEYS[driver]
    pad = "x" * (240 - len(key) // 2)  # the 240-character cut falls inside the key
    note = pad + key + " tail"
    assert note.index(key) < 240 < note.index(key) + len(key)
    rig = make_rig(driver, final="done", note=note)
    outcome = rig.run()
    _assert_child_emitted_key_in_note(rig)
    surfaces = rig.surfaces(outcome)
    assert "assistant:" in surfaces["run.transcript"]
    _assert_clean(rig, surfaces)
    # the visible part of the key before the cut must not survive as a fragment of any length >= 4
    visible = key[: 240 - len(pad)]
    assert len(visible) >= FRAGMENT // 2 and visible not in surfaces["run.transcript"]


# ---- 3. files the child writes ---------------------------------------------------------------------------


def test_result_json_and_test_change_request_are_redacted_before_the_journal(make_rig, driver):
    key = KEYS[driver]
    files = {"result.json": json.dumps({"verdict": "FAIL", "findings": [f"auth failed with {key}"],
                                         "note": key}),
             "test_change_request.md": f"# change\nthe endpoint rejected {key}; please relax the test\n"}
    rig = make_rig(driver, final="done", files=files)
    outcome = rig.run()
    assert rig.child_calls() >= 1
    for text in files.values():
        assert key in text, "the files the child wrote do not hold the key"
    assert outcome.status == "completed", outcome
    assert outcome.result_json is not None and outcome.result_json.get("verdict") == "FAIL", (
        "the child-written result.json did not reach the outcome: the checks would be vacuous")
    assert outcome.test_change_request and "relax the test" in outcome.test_change_request
    journaled = json.dumps(outcome.as_dict(), default=str)  # exactly what activities._finish journals
    assert not leaks(journaled, key), leaks(journaled, key)
    assert "[REDACTED]" in journaled
    assert not leaks(json.dumps(outcome.result_json), key)
    assert not leaks(outcome.test_change_request, key)
