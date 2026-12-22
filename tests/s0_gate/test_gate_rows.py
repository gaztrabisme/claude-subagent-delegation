"""The S0 gate cannot pass on empty, malformed or gamed inputs (plan attack A, F1-F10)."""
from __future__ import annotations

import importlib.util
import json
import xml.etree.ElementTree as ET
from pathlib import Path

import pytest

_SPEC = importlib.util.spec_from_file_location(
    "s0_gate", Path(__file__).resolve().parents[2] / "scripts" / "s0_gate.py")
assert _SPEC and _SPEC.loader
gate = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(gate)

PASS, FAIL, NM = gate.PASS, gate.FAIL, gate.NM


@pytest.fixture
def s0(tmp_path, monkeypatch):
    monkeypatch.setattr(gate, "S0", tmp_path)
    return tmp_path


def _jsonl(path: Path, rows: list) -> None:
    path.write_text("\n".join(json.dumps(r) for r in rows) + "\n")


def _c3_row(end="ACCEPTED", reader="ACCEPTED", by="random", **kw):
    row = {"end_status": end, "reader_status": reader, "sampled_by": by,
           "reader_family": "mistral", "builder_family": "deepseek", "status_version": 1}
    row.update(kw)
    return row


def _good_c3(n_random=30):
    return [_c3_row(by="stratified") for _ in range(5)] + [_c3_row() for _ in range(n_random)]


# --- status set ---------------------------------------------------------------

def test_gate_status_set_matches_the_engine():
    statuses = pytest.importorskip("subagent.statuses")  # lands with S0 step 1

    assert {s.value for s in statuses.EndStatus} == gate.STATUSES


# --- REPLAY (F1) -------------------------------------------------------------

def _junit(cases: dict[str, str | None], errors: int = 0) -> ET.Element:
    suite = ET.Element("testsuite", errors=str(errors))
    for name, child in cases.items():
        tc = ET.SubElement(suite, "testcase", name=name)
        if child:
            ET.SubElement(tc, child)
    return suite


ALL: dict[str, str | None] = {f"test_replay_{c}": None for c in gate.REPLAYS}


def test_replay_all_clean_passes():
    assert gate.judge_replay(0, _junit(ALL))[0] == PASS


@pytest.mark.parametrize("child", ["skipped", "failure", "error"])
def test_replay_a_non_clean_case_fails(child):
    cases = dict(ALL, test_replay_G18=child)
    assert gate.judge_replay(1, _junit(cases))[0] == FAIL


def test_replay_prefix_lookalike_does_not_count():
    cases = {k: v for k, v in ALL.items() if k != "test_replay_G18"}
    cases["test_replay_G18_extra"] = None
    assert gate.judge_replay(0, _junit(cases))[0] == FAIL


def test_replay_duplicate_name_fails():
    root = _junit(ALL)
    ET.SubElement(ET.SubElement(root, "testcase", name="test_replay_G8"), "skipped")
    assert gate.judge_replay(0, root)[0] == FAIL


def test_replay_nonzero_pytest_exit_fails():
    assert gate.judge_replay(2, _junit(ALL))[0] == FAIL


def test_replay_suite_errors_fail():
    assert gate.judge_replay(0, _junit(ALL, errors=1))[0] == FAIL


# --- C3 (F2-F5) ----------------------------------------------------------------

def test_c3_good_sample_passes(s0):
    _jsonl(s0 / "c3-sample.jsonl", _good_c3())
    assert gate.row_c3()[0] == PASS


@pytest.mark.parametrize("bad", [
    {"end_status": None, "reader_status": None},
    {"end_status": "COMPLETED_UNVERIFIED"},
    {"sampled_by": "other"},
    {"reader_family": None},
    {"builder_family": ""},
    {"reader_family": "DeepSeek"},
    {"status_version": None},
    {"status_version": True},
])
def test_c3_invalid_row_fails(s0, bad):
    rows = _good_c3()
    rows[-1] = {**rows[-1], **bad}
    _jsonl(s0 / "c3-sample.jsonl", rows)
    assert gate.row_c3()[0] == FAIL


def test_c3_all_rows_missing_version_fails(s0):
    rows = [{k: v for k, v in r.items() if k != "status_version"} for r in _good_c3()]
    _jsonl(s0 / "c3-sample.jsonl", rows)
    assert gate.row_c3()[0] == FAIL


def test_c3_bound_uses_random_rows_only(s0):
    """Many agreeing stratified rows cannot dilute mislabels in the random sample."""
    strat = [_c3_row(by="stratified") for _ in range(200)]
    rand = [_c3_row() for _ in range(27)] + [_c3_row(reader="NO_EDIT") for _ in range(3)]
    _jsonl(s0 / "c3-sample.jsonl", strat + rand)
    assert gate.row_c3()[0] == FAIL


def test_c3_too_few_random_is_not_measured(s0):
    _jsonl(s0 / "c3-sample.jsonl", _good_c3(n_random=29))
    assert gate.row_c3()[0] == NM


# --- BY2 (F6, F7) --------------------------------------------------------------

def _by2(s0, vendors):
    (s0 / "by2.json").write_text(json.dumps({"window": "w", "vendors": vendors}))


GOOD_BY2 = {"anthropic": {"metered": 100, "vendor_meter": 105},
            "deepseek": {"metered": 10, "vendor_meter": 10.5}}


def test_by2_good_passes(s0):
    _by2(s0, GOOD_BY2)
    assert gate.row_by2()[0] == PASS


def test_by2_missing_required_vendor_is_not_pass(s0):
    _by2(s0, {"anthropic": GOOD_BY2["anthropic"]})
    assert gate.row_by2()[0] != PASS


@pytest.mark.parametrize("val", ["nan", float("nan"), float("inf"), -1, 0, None, True])
def test_by2_bad_meter_is_not_pass(s0, val):
    _by2(s0, {**GOOD_BY2, "deepseek": {"metered": 10, "vendor_meter": val}})
    assert gate.row_by2()[0] != PASS


# --- C1 (F8, F9) ---------------------------------------------------------------

def test_c1_good_passes_with_interval(s0):
    _jsonl(s0 / "c1-tasks.jsonl", [{"accepted": True, "coord_tokens": 1000 + i} for i in range(10)]
           + [{"accepted": False, "coord_tokens": 500}])
    status, detail = gate.row_c1(PASS)
    assert status == PASS and "95%" in detail


@pytest.mark.parametrize("bad", [
    {"accepted": True, "coord_tokens": -1},
    {"accepted": True, "coord_tokens": float("nan")},
    {"accepted": "yes", "coord_tokens": 1},
    {"accepted": True, "coord_tokens": None},
])
def test_c1_invalid_row_fails(s0, bad):
    rows = [{"accepted": True, "coord_tokens": 1000} for _ in range(10)] + [bad]
    _jsonl(s0 / "c1-tasks.jsonl", rows)
    assert gate.row_c1(PASS)[0] == FAIL


def test_c1_waits_for_by2():
    assert gate.row_c1(FAIL)[0] == NM


def test_c1_bootstrap_resamples_acceptance():
    pairs = [(True, 100.0)] * 5 + [(False, 100.0)] * 5
    lo, hi, _ = gate.bootstrap_ratio(pairs)
    assert lo < 200 < hi  # point 200; varies only if acceptance is resampled


# --- G12 (F10) -----------------------------------------------------------------

@pytest.mark.parametrize("payload", [
    {"AU1": 0.9, "RK1": 0, "RV1": 0},
    {"AU1": False, "RK1": 0, "RV1": 0},
    {"AU1": -1, "RK1": 0, "RV1": 0},
    {"AU1": 0, "RK1": 0},
    {"AU1": "0", "RK1": 0, "RV1": 0},
])
def test_g12_bad_counts_fail(payload):
    assert gate.judge_g12(json.dumps(payload))[0] == FAIL


def test_g12_zeros_pass():
    assert gate.judge_g12(json.dumps({"AU1": 0, "RK1": 0, "RV1": 0}))[0] == PASS
