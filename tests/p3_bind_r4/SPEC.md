# P3-BIND r4: adoption leaves no ownership record; a `run -d` that raises is reconciled

Defects (wiki/status/p2-canary/REVIEW-P3BIND-R3-deepseek.md, findings 1 and 3, on 2cb3b10):

1. An adopted holder (adopted at the pre-check, or after a `run -d` name conflict) is added to
   `self._holders`. If that name later belongs to a container without our label (an operator or
   another process replaced the holder), the stale record counts as ownership. A not-running one
   is force-removed and a running one is adopted, against `tests/p3_bind_r3/SPEC.md` items 2,
   3 and 5.
2. `_run_cli` raises `IsolationError` (`timeout`, `cli_failed`) instead of returning a non-zero
   code. The holder `run -d` call is not reconciled in that case. The reason is not normalised,
   and a holder the CLI created before the error can be left behind.

All of `tests/p3_bind_r3/SPEC.md` still holds. r4 adds:

## Required behaviour

1. **Only a holder this object ran is recorded.** The in-memory record (r3 SPEC item 2, kept
   for the shared fake) holds a name only after this object's own `run -d` returned 0 and the
   holder read as running. Adoption (pre-check or after a run failure) never creates or keeps
   that record. An adopted holder is re-proven by its label on every call.
2. **After an adoption, a same-name container that is not provably ours is not ours.** It may
   be stopped, created or running, with no label, another slot, another key or a padded value.
   `ensure_gateway` on the adopting object raises `IsolationError` reason `holder_conflict`.
   It runs no kill, stop, rm or delete on it, and the container stays exactly as it was. This
   holds for all three ways of adopting: at the pre-check, after a `run -d` name conflict, and
   after a raised `run -d` (item 3).
   An adopted holder that later stops while still carrying our exact label is replaced, as
   before. Repeated calls on the adopting object adopt again without a run.
3. **A `run -d` that raises `IsolationError` is reconciled.** The code inspects the holder name
   and then:
   - nothing there: raise `holder_failed`, and leave nothing behind. A later call can retry.
   - our exact label and running (the CLI made and started it before the error): adopt it and
     return normally. No second run and no removal. Item 1 applies, so this records nothing.
   - our exact label and not running: remove it, then raise `holder_failed`. The call leaves no
     holder behind.
   - anything else (unlabelled or another label, in any state): raise `holder_conflict` and
     leave it untouched.
   A raised run never surfaces as reason `timeout` or `cli_failed` from `ensure_gateway`.
   `bridge_proxy` builds nothing when `ensure_gateway` raises.

## Not in scope (residuals for the coordinator)

- Finding 2 (the per-name lock is process-local; there is a cross-process replace race) needs
  two processes. These tests do not cover it.
- Finding 4 (adoption does not re-check the holder's hardening) remains deferred, as in r3.
- A holder this object ran that is later swapped for an unlabelled stopped container is still
  replaced through the record. The locked `tests/p3_bind` stopped-holder test needs the record,
  because the shared fake prints no labels. Narrowing it needs a test change request against
  that suite.

## Files

- `conftest.py`: imports the r3 fixtures, including the autouse `r3_cli` that puts
  `tests/p3_bind_r3/fake_container_r3.py` on PATH. It adds `on_holder_run` (replaces only the
  holder's `run` CLI call on one backend object), `raising` (a hook that raises
  `IsolationError`, optionally after the fake CLI ran) and `replace_with` (swaps the container
  under the holder name).
- `test_ownership_record.py`: the tests.

No earlier suite or shared fake is edited.

Run: `.venv/bin/python -m pytest -q tests/p3_bind_r4 tests/p3_bind_r3 tests/p3_bind tests/p3_bind_r2`.
Expected on 2cb3b10: r4 has 32 failures and 2 passes; the earlier 114 pass.
- Finding 1: adoption is recorded, so the replaced container is removed or adopted, giving
  "DID NOT RAISE".
- Finding 3: the raised `timeout`/`cli_failed` propagates unreconciled.
- The 2 that pass are guard tests: re-adoption without a run, and replacement of a stopped
  labelled holder.

A reference fix held outside the worktree passed all 148 tests of the four suites. It drops the
two adoption `_holders.add` calls and reconciles a raised run as in item 3.
