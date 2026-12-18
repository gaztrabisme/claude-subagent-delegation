"""package_retro.py --tripwire: the quagmire check, on small ledgers (offline)."""

import json
import subprocess
import sys
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "package_retro.py"


def f(rnd, finding, cls="other", source="rev"):
    return {"round": rnd, "finding": finding, "class": cls, "source": source}


def fix(rnd, cls):
    return {"round": rnd, "fixed_class": cls, "source": "builder"}


def run(tmp_path, pkg, lines=None, raw=None):
    d = tmp_path / "findings"
    d.mkdir(exist_ok=True)
    if raw is not None:
        (d / f"{pkg}.jsonl").write_text(raw)
    elif lines is not None:
        (d / f"{pkg}.jsonl").write_text("".join(json.dumps(x) + "\n" for x in lines))
    return subprocess.run(
        [sys.executable, str(SCRIPT), "--tripwire", pkg, "--findings-dir", str(d)],
        capture_output=True, text=True,
    )


def test_clean_package_exits_0(tmp_path):
    r = run(tmp_path, "G1", [f(1, "a"), f(2, "a"), f(3, "a")])
    assert r.returncode == 0, r.stdout + r.stderr


def test_single_round_exits_0(tmp_path):
    r = run(tmp_path, "G1", [f(1, "a", "input-shape"), f(1, "b", "rule-order")])
    assert r.returncode == 0, r.stdout + r.stderr


def test_malformed_json_exits_2_naming_line(tmp_path):
    good = json.dumps(f(1, "a"))
    r = run(tmp_path, "G1", raw=good + "\n{not json\n" + good + "\n")
    assert r.returncode == 2
    assert "line 2" in (r.stdout + r.stderr)


def test_bad_class_exits_2_naming_line(tmp_path):
    bad = json.dumps(f(1, "a", "weather"))
    r = run(tmp_path, "G1", raw=json.dumps(f(1, "x")) + "\n" + bad + "\n")
    assert r.returncode == 2
    assert "line 2" in (r.stdout + r.stderr)


def test_missing_field_exits_2(tmp_path):
    r = run(tmp_path, "G1", raw=json.dumps({"round": 1, "finding": "a"}) + "\n")
    assert r.returncode == 2
    assert "line 1" in (r.stdout + r.stderr)


def test_non_int_round_exits_2(tmp_path):
    rec = f(1, "a")
    rec["round"] = "1"
    r = run(tmp_path, "G1", raw=json.dumps(rec) + "\n")
    assert r.returncode == 2
    assert "line 1" in (r.stdout + r.stderr)


def test_missing_ledger_exits_2_not_0(tmp_path):
    r = run(tmp_path, "NOPE")
    assert r.returncode == 2
    assert "no ledger" in (r.stdout + r.stderr)


def test_rule_a_two_new_rounds_in_a_row_trips(tmp_path):
    r = run(tmp_path, "G1", [f(1, "a"), f(2, "b"), f(3, "c")])
    assert r.returncode == 1
    assert "round" in r.stdout


def test_rule_a_not_tripped_when_last_round_only_repeats(tmp_path):
    r = run(tmp_path, "G1", [f(1, "a"), f(2, "b"), f(3, "b")])
    assert r.returncode == 0, r.stdout


def test_rule_a_repeat_ignores_case_and_spacing(tmp_path):
    r = run(tmp_path, "G1", [f(1, "a"), f(2, "b"), f(3, "  B ")])
    assert r.returncode == 0, r.stdout


def test_rule_b_class_recurs_after_fix_trips(tmp_path):
    r = run(tmp_path, "G1", [
        f(1, "a", "process-lifetime"), fix(1, "process-lifetime"),
        f(2, "a", "process-lifetime"),
    ])
    assert r.returncode == 1
    assert "process-lifetime" in r.stdout


def test_rule_b_same_class_without_fix_is_clear(tmp_path):
    r = run(tmp_path, "G1", [f(1, "a", "process-lifetime"), f(2, "a", "process-lifetime")])
    assert r.returncode == 0, r.stdout


def test_rule_b_other_class_after_fix_is_clear(tmp_path):
    r = run(tmp_path, "G1", [
        f(1, "a", "process-lifetime"), fix(1, "process-lifetime"),
        f(2, "a", "path-identity"),
    ])
    assert r.returncode == 0, r.stdout


def test_rule_b_finding_in_the_fix_round_does_not_count(tmp_path):
    r = run(tmp_path, "G1", [
        f(1, "a", "who-can-act"), fix(1, "who-can-act"), f(1, "b", "who-can-act"),
    ])
    assert r.returncode == 0, r.stdout


def test_rule_b_malformed_fix_class_exits_2(tmp_path):
    r = run(tmp_path, "G1", [f(1, "a"), fix(1, "bogus")])
    assert r.returncode == 2
    assert "line 2" in (r.stdout + r.stderr)


def test_non_consecutive_pair_is_clear(tmp_path):
    # new findings in rounds 2 and 4 with a clean round 3 (no lines) between
    r = run(tmp_path, "G1", [f(1, "a"), f(2, "b"), f(4, "c")])
    assert r.returncode == 0, r.stdout


def test_non_consecutive_pair_with_repeat_round_between_is_clear(tmp_path):
    r = run(tmp_path, "G1", [f(1, "a"), f(2, "b"), f(3, "a"), f(4, "c")])
    assert r.returncode == 0, r.stdout


def test_unsorted_ledger_is_read_by_round_number(tmp_path):
    r = run(tmp_path, "G1", [f(3, "c"), f(1, "a"), f(2, "b")])
    assert r.returncode == 1


def test_path_traversal_package_name_refused(tmp_path):
    r = run(tmp_path, "../x")
    assert r.returncode == 2
    assert "invalid package" in (r.stdout + r.stderr)


def test_round_one_counts_so_two_new_rounds_trip(tmp_path):
    # literal rule: round 1 included, two rounds in a row each with something new
    r = run(tmp_path, "G1", [f(1, "a"), f(2, "b")])
    assert r.returncode == 1, r.stdout
    assert "(a)" in r.stdout
