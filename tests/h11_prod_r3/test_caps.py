"""Caps are decided on the raw file, before redaction (claude and dsh).

`.subagent/test_change_request.md` is clipped to 16 KiB and `.subagent/result.json` is rejected over 64 KiB.
Redaction must see the whole file (a key cut by the cap leaves a prefix that no longer matches), and the
result.json size check must not be changed by what redaction does to the length."""

from __future__ import annotations

import json

import pytest

from ..h11_prod_r2 import _helpers as r2
from ._helpers import FRAGMENT, KEYS, Rig, leaks

TCR_CAP = 16 * 1024
RESULT_CAP = 64 * 1024


def _emitted_files(files: dict[str, str], key: str) -> None:
    assert any(key in text for text in files.values()), "the files the child wrote do not hold the key"


@pytest.mark.parametrize("visible", [FRAGMENT + 2, FRAGMENT + 8, FRAGMENT + 14])
def test_a_key_straddling_the_16_kib_test_change_request_cap_leaves_no_long_prefix(
        make_rig, driver, visible):
    key = KEYS[driver]
    # `visible` characters of the key fall inside the first TCR_CAP + 1 characters; the rest does not.
    start = TCR_CAP + 1 - visible
    text = "# change\nplease relax the test\n" + "x" * (start - 31) + key + " tail\n"
    assert text.index(key) == start and len(text) > TCR_CAP + 1
    assert text[:TCR_CAP + 1].count(key) == 0 and key[:visible] in text[:TCR_CAP + 1]
    rig = make_rig(driver, final="done", files={"test_change_request.md": text})
    outcome = rig.run()
    assert rig.child_calls() >= 1 and outcome.status == "completed", outcome
    _emitted_files({"t": text}, key)
    tcr = outcome.test_change_request
    assert tcr and tcr.startswith("# change"), "the child's file did not reach the outcome"
    assert len(tcr) <= TCR_CAP
    assert not leaks(tcr, key), leaks(tcr, key)
    # no run of 12 or more key characters, from any offset, survives at the cut
    for i in range(len(key) - FRAGMENT + 1):
        assert key[i:i + FRAGMENT] not in tcr, f"key[{i}:{i + FRAGMENT}] survived the clip"
    assert not leaks(json.dumps(outcome.as_dict(), default=str), key)


def test_a_key_wholly_inside_the_cap_is_still_redacted_and_the_text_kept(make_rig, driver):
    key = KEYS[driver]
    text = "# change\nrejected " + key + "\nplease relax the test\n"
    rig = make_rig(driver, final="done", files={"test_change_request.md": text})
    outcome = rig.run()
    assert rig.child_calls() >= 1 and key in text
    assert "relax the test" in (outcome.test_change_request or "")
    assert "[REDACTED]" in outcome.test_change_request
    assert not leaks(outcome.test_change_request, key)


def _json_with_padding(key: str, pad: int) -> str:
    return json.dumps({"verdict": "FAIL", "note": key}) + " " * pad


def test_an_oversized_result_json_is_rejected_even_when_redaction_would_shrink_it_under_the_cap(
        make_rig, driver):
    key = KEYS[driver]
    body = _json_with_padding(key, RESULT_CAP + 400)
    assert len(body) > RESULT_CAP and len(body) - (len(key) - len("[REDACTED]")) < RESULT_CAP + 1000
    # the first RESULT_CAP + 1 characters hold the whole JSON (the padding is whitespace), so a check made
    # after redacting that clipped text would pass it
    assert json.loads(body[:RESULT_CAP + 1])["note"] == key
    rig = make_rig(driver, final="done", files={"result.json": body})
    outcome = rig.run()
    assert rig.child_calls() >= 1 and outcome.status == "completed", outcome
    assert key in body
    assert outcome.result_json is None, "an over-cap result.json was accepted"
    assert outcome.verdict is None
    assert not leaks(json.dumps(outcome.as_dict(), default=str), key)


@pytest.fixture
def short_key(monkeypatch):
    """A provider key shorter than the "[REDACTED]" marker, so redaction makes text longer."""
    short = "s3cr3tK8"
    for name in KEYS:
        monkeypatch.setitem(r2.KEYS, name, short)
    return short


def test_a_valid_result_json_just_under_the_cap_is_not_dropped_because_redaction_lengthens_it(
        tmp_path, monkeypatch, short_key, driver):
    key = short_key
    items = [key] * 5900
    body = json.dumps({"verdict": "PASS", "items": items}, separators=(",", ":"))
    assert len(body) <= RESULT_CAP, len(body)
    assert len(body) + body.count(key) * (len("[REDACTED]") - len(key)) > RESULT_CAP
    rig = Rig(tmp_path, monkeypatch, driver, final="done", files={"result.json": body})
    try:
        outcome = rig.run()
        assert rig.child_calls() >= 1 and outcome.status == "completed", outcome
        assert rig.key == key
        assert outcome.result_json is not None, "a valid in-cap result.json was dropped after redaction"
        assert outcome.verdict == "PASS" and len(outcome.result_json["items"]) == 5900
        assert set(outcome.result_json["items"]) == {"[REDACTED]"}
        assert key not in json.dumps(outcome.result_json)
    finally:
        rig.close()
