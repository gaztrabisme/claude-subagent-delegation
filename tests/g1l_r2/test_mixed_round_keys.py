"""G1l round 2, item 1: entries are grouped by the round VALUE, whichever key carries it.

One delegation may hold an entry with ``round_index`` and another run's entry with only
``round``. Same value means the same round. Inside a group of more than one distinct run, an
entry without ``status_source == "worker"`` is unjudgeable. Tests marked "guard" pass on the
current code as well.
"""

from __future__ import annotations

from ..g1k.test_c_builder_counting import worker  # noqa: F401
from ..rr12_t3.test_counting_rules import (  # noqa: F401
    PASS,
    builder,
    deleg,
    entry,
    run_rec,
    settings_env,
)


def keyed(e: dict, key: str, value) -> dict:
    e[key] = value
    return e


def test_mixed_keys_same_value_are_one_round_unjudgeable(tmp_path, capsys):
    # Fable's case: w1 has round_index=1, w2 only round=1, no status_source on either.
    recs = [run_rec("w1", True), run_rec("w2", True),
            deleg("d1", [keyed(entry("w1", PASS), "round_index", 1),
                         keyed(entry("w2", PASS), "round", 1)])]
    b = builder(tmp_path, recs, capsys)
    assert b["verified_passed"] == 0
    assert b["unjudgeable_pre_s132"] == 2


def test_mixed_keys_reversed_order_same_result(tmp_path, capsys):
    recs = [run_rec("w1", True), run_rec("w2", True),
            deleg("d1", [keyed(entry("w2", PASS), "round", 1),
                         keyed(entry("w1", PASS), "round_index", 1)])]
    b = builder(tmp_path, recs, capsys)
    assert b["verified_passed"] == 0
    assert b["unjudgeable_pre_s132"] == 2


def test_mixed_keys_only_worker_stamped_entry_is_judged(tmp_path, capsys):
    recs = [run_rec("w1", True), run_rec("w2", True),
            deleg("d1", [keyed(worker("w1", "done"), "round_index", 2),
                         keyed(entry("w2", PASS), "round", 2)])]
    b = builder(tmp_path, recs, capsys)
    assert b["verified_passed"] == 1
    assert b["unjudgeable_pre_s132"] == 1


def test_mixed_keys_both_worker_stamped_use_own_status(tmp_path, capsys):
    # guard: judged on own status either way
    recs = [run_rec("w1", True), run_rec("w2", True),
            deleg("d1", [keyed(worker("w1", "done"), "round_index", 1),
                         keyed(worker("w2", "failed"), "round", 1)])]
    b = builder(tmp_path, recs, capsys)
    assert b["runs"] == 2 and b["verified_passed"] == 1
    assert b["unjudgeable_pre_s132"] == 0


def test_mixed_keys_different_values_are_sequential(tmp_path, capsys):
    # guard: round_index=1 and round=2 are different rounds, so both stay judgeable
    recs = [run_rec("a", True), run_rec("b", True),
            deleg("d1", [keyed(entry("a", PASS), "round_index", 1),
                         keyed(entry("b", PASS), "round", 2)])]
    b = builder(tmp_path, recs, capsys)
    assert b["verified_passed"] == 2
    assert b["unjudgeable_pre_s132"] == 0


def test_same_run_twice_in_one_round_is_not_a_parallel_group(tmp_path, capsys):
    # one distinct run in the group: not parallel, so judgeable
    recs = [run_rec("a", True),
            deleg("d1", [keyed(entry("a", PASS), "round_index", 1),
                         keyed(entry("a", PASS), "round", 1)])]
    b = builder(tmp_path, recs, capsys)
    assert b["unjudgeable_pre_s132"] == 0
    assert b["verified_passed"] >= 1


def test_value_equal_across_key_names_with_three_runs(tmp_path, capsys):
    recs = [run_rec("a", True), run_rec("b", True), run_rec("c", True),
            deleg("d1", [keyed(entry("a", PASS), "round_index", 1),
                         keyed(entry("b", PASS), "round", 1),
                         keyed(entry("c", PASS), "round_index", 1)])]
    b = builder(tmp_path, recs, capsys)
    assert b["verified_passed"] == 0
    assert b["unjudgeable_pre_s132"] == 3
