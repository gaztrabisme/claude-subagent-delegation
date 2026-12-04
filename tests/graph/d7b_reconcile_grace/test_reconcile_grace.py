"""D7b: reconcile never kills a root that is not older than START_GRACE_S (CONTRACT-D7b)."""

from __future__ import annotations

import pytest

from subagent.graph.admission import START_GRACE_S


def _counts(st, root):
    conn = st.store.read()
    queue = conn.execute("SELECT COUNT(*) FROM queue WHERE root_run_id=?", (root,)).fetchone()[0]
    journal = [(e.request_id, e.phase) for e in st.journal.for_root(root)]
    return queue, journal


def _make(st, name, *, created_offset):
    """Open a root stamped `now + created_offset`, with one queued request; clock back at `now`."""
    now = st.clock.now
    st.clock.now = now + created_offset
    root = st.root(name)
    st.clock.now = now
    st.enq(f"{name}/t1", root_path=root)
    return root


def _reconcile_dead(st):
    return st.admission.reconcile(root_live=lambda r: False)


@pytest.mark.parametrize("offset", [0.003, 5.0, 3600.0], ids=["ms-ahead", "5s-ahead", "1h-ahead"])
def test_root_created_after_reconcile_clock_survives(stack, offset):
    root = _make(stack, "gr-fut", created_offset=offset)
    before = _counts(stack, root)
    assert before[0] == 1 and before[1]

    report = _reconcile_dead(stack)

    assert report.dead == []
    assert stack.ledger.account(root).state == "open"
    assert _counts(stack, root) == before


def test_root_created_exactly_now_survives(stack):
    root = _make(stack, "gr-now", created_offset=0.0)
    before = _counts(stack, root)
    report = _reconcile_dead(stack)
    assert report.dead == []
    assert stack.ledger.account(root).state == "open"
    assert _counts(stack, root) == before


@pytest.mark.parametrize("age", [0.001, START_GRACE_S / 2, START_GRACE_S - 0.001])
def test_root_inside_grace_survives(stack, age):
    root = _make(stack, "gr-in", created_offset=-age)
    before = _counts(stack, root)
    report = _reconcile_dead(stack)
    assert report.dead == []
    assert stack.ledger.account(root).state == "open"
    assert _counts(stack, root) == before


def test_root_older_than_grace_that_is_not_live_is_killed(stack):
    root = _make(stack, "gr-old", created_offset=-(START_GRACE_S + 1.0))
    report = _reconcile_dead(stack)
    assert report.dead == [root]
    assert stack.ledger.account(root).state == "dead"
    assert _counts(stack, root)[0] == 0


def test_root_older_than_grace_that_is_live_is_recovered(stack):
    root = _make(stack, "gr-live", created_offset=-(START_GRACE_S + 1.0))
    before = _counts(stack, root)
    report = stack.admission.reconcile(root_live=lambda r: True)
    assert report.dead == []
    assert root in report.recovered
    assert stack.ledger.account(root).state == "open"
    assert _counts(stack, root) == before


def test_old_and_new_roots_together_only_the_old_one_dies(stack):
    old = _make(stack, "gr-a-old", created_offset=-(START_GRACE_S + 30.0))
    new = _make(stack, "gr-b-new", created_offset=0.003)
    report = _reconcile_dead(stack)
    assert report.dead == [old]
    assert stack.ledger.account(old).state == "dead"
    assert stack.ledger.account(new).state == "open"


def test_race_root_opened_after_reconcile_read_its_clock(stack):
    """GraphService.start opens the root (clock T+3ms) after reconcile took `now`=T."""
    t = stack.clock.now
    calls = {"n": 0, "opened": None}
    real = stack.clock

    def reconcile_clock():
        calls["n"] += 1
        if calls["n"] == 2 and calls["opened"] is None:
            # reconcile's `now` is read, then open_root lands before the roots SELECT
            real.now = t + 0.003
            calls["opened"] = stack.root("gr-race")
            real.now = t
        return t

    stack.admission.clock = reconcile_clock
    report = stack.admission.reconcile(root_live=lambda r: False)  # describe: NOT_FOUND

    root = calls["opened"]
    assert root is not None, "the race hook never fired; reconcile reads its clock differently"
    assert report.dead == []
    assert stack.ledger.account(root).state == "open"
