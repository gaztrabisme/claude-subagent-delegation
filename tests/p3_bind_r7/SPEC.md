# P3-BIND r7: destroy removes the holder only when its label proves it is ours

Source: wiki/status/p2-canary/REVIEW-P3BIND-R6-neon.md finding 1, on 39adbda.

On 39adbda, `destroy()` checks the label only when a conflict was recorded for the allocation.
Otherwise it sweeps `subagent-hold-<slot>` by name (`_destroy_one`, inspect exit code only).
Every cleanup that runs before `ensure_gateway` reaches its first holder probe therefore removes
a holder that is not ours:
- in runs.py `_execute_container`: a failure in `check_spawn`, `copy_in` or `worker_route`, or
  `_closing`;
- an early exit from `session()`;
- `cancel()` caught at `ensure_gateway`'s check before or after taking the lock.

The coordinator's ruling (the simplest design) is that ownership is decided by the label alone.

## Required behaviour

1. **Label-only removal, on every path.** `destroy(vm)` runs `container inspect
   subagent-hold-<slot>` and decides from that inspect alone. The conflict record and this
   object's own run record (`_holders`) play no part in the decision.
   - **Inspect exits non-zero (no container):** the holder goes in `report.missing`, as today.
   - **Inspect is a JSON list whose first row is an object with
     `configuration.labels["subagent.holder"] == str(vm.slot)`:** the holder is removed as
     before (`kill`/`stop`/`rm -f`). It is listed in `removed`, or in `failed` if it survives,
     and then `DestroyFailed` is raised.
   - **Anything else** (no labels, another key, another slot's value, or an inspect that raises
     or prints something other than a JSON list of objects): the container is left in place,
     with no `kill`, `stop`, `rm` or `delete` naming it.
2. **The report says so.** `DestroyReport` gains a field `kept: dict[str, str]`, defaulting to
   empty. A holder left under item 1 is listed there, mapped to a non-empty reason. It is not in
   `removed`, `missing` or `failed`, and leaving it does not raise `DestroyFailed`. The field is
   additive; existing constructors and the three existing fields are unchanged. The slot's
   other containers, volume and network are destroyed as before.
3. **Paths pinned** (holders on the name before the allocation: unlabelled running, unlabelled
   stopped, a foreign label, another slot's label, and our own label behind an unreadable
   inspect):
   - **runs.py:** `check_spawn` raises, `copy_in` raises, `worker_route` raises, or `_closing`
     is set after `copy_in`. In each case the proxy is never built and no worker runs. The
     holder is unchanged and the slot network and volume are gone.
   - **`session()`:**
     - the body raises before `ensure_gateway`;
     - the body exits cleanly without it;
     - `cancel()` before `ensure_gateway` (the check before the lock raises `cancelled`);
     - `cancel()` landing after the first `_check_cancelled` call (the check after the lock
       raises `cancelled`).
   - **direct:** `create` then `destroy`, from the same object and from a fresh one, with
     `report.kept` checked.
4. **Our own holder is still removed:**
   - a clean run through runs.py leaves nothing;
   - a run that fails after the holder started (the worker `run` raises) leaves nothing;
   - `ensure_gateway` then `destroy`, from the same object and from a fresh one, lists it in
     `removed`;
   - our labelled stopped holder left by an earlier process is removed;
   - `session()` with `ensure_gateway` leaves nothing;
   - nothing left after a failed `ensure_gateway`;
   - nothing on the name is reported `missing`.

The tests do not depend on the conflict record. Each direct test uses its own slot token, and
the runs.py tests use the token runs.py makes.

## Conflicts with earlier locked suites

Nine locked tests contradict label-only ownership as they stand (TCR.md):
- seven in `tests/p3_bind`, because the shared fake's `container inspect` prints no labels;
- two in `tests/p3_bind_r6`, because they observe the conflict record through a destroy that
  sweeps an unreadable holder by name.

None of them is edited here. TCR.md proposes the changes, classes each one, and names a
compensating check. A build for r7 cannot pass those nine until the TCRs are decided.

## Files

- `conftest.py`: re-exports the r6/r5 fixtures, including the autouse r3 fake CLI with labels.
  It adds `tok` (a unique slot token) and `garble_holder_inspect` (a class-level hook, so the
  backend runs.py builds also sees an unreadable holder inspect).
- `test_r7_label_only_destroy.py`: the tests.
- `TCR.md`: the test change requests.

Run: `.venv/bin/python -m pytest -q tests/p3_bind_r7`.
Expected on 39adbda: 50 failed and 8 passed. The 8 that pass are the item-4 guards.
