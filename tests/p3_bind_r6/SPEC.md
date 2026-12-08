# P3-BIND r6: record the conflict before the gates; no stale record; a failed destroy keeps it

Source: wiki/status/p2-canary/REVIEW-P3BIND-R5-neon.md, reviewing e283f6f. Every earlier SPEC
(`tests/p3_bind`, `_r2` to `_r5`) still holds.

## Findings checked against e283f6f

- **Finding 1 (major): confirmed.** `_ensure_gateway_locked` reads the holder, finds it is not
  ours, and then runs the slot, image and network gates and `_check_cancelled()`. Only after
  that does it reach `run -d`. `ensure_gateway` records a conflict only for the reason
  `holder_conflict`. A gate refusal or a cancel therefore leaves no record, and the caller's
  `destroy(vm)` sweeps the foreign holder by name.
- **Finding 2 (minor): confirmed.** `destroy` calls `_clear_conflict(vm)` before the volume and
  network steps and before `raise DestroyFailed`. A retried `destroy` then sweeps the foreign
  holder.
- **Finding 3: wrong, not pinned as a defect.** `kind, row = self._holder_probe(holder)` leaves
  `kind` unused, but ruff's F841 does not flag tuple unpacking by default.
  `ruff check src/subagent/vm.py` passes on e283f6f. The requested ruff test is kept as a
  regression check and passes there.

## Required behaviour

1. **Record before the gates.** Suppose the first holder inspect in `ensure_gateway` finds a
   container that is not proven ours: no exact `subagent.holder=<slot>` label and not in this
   object's own run record. This includes an inspect that is unreadable (raised, or not a JSON
   list of objects). Then the conflict for `(vm.slot, vm.slot_token)` is recorded before any
   spawn gate or the post-gate cancel check runs.
   - If a gate then raises `SpawnRefused` (`image_unlocked`, `image_digest_mismatch`,
     `network_not_internal`, and so on), or the cancel check raises `cancelled`, that exact
     error reaches the caller.
   - A later `destroy(vm)` leaves the foreign holder untouched: no kill, stop, rm or delete
     names it. This holds for the same backend object, another one in the process, and
     `session()`. The slot's network and volume are still removed.
   - With no container at the first inspect, a gate refusal records nothing.
2. **No stale record.** If `run -d` fails and the reconciling inspect reports no container
   (`holder_failed`), the allocation's conflict record is cleared. That covers a record left by
   an earlier `holder_conflict` and one set at the first inspect under item 1.
   After that, `destroy(vm)` treats the slot as unrecorded and sweeps the holder name as before.
   The tests observe this with our own labelled holder on the name and a `destroy` whose first
   holder inspect is unreadable:
   - with a stale record, the holder is left;
   - without one, it is removed and listed in `report.removed`.
3. **A failed destroy keeps the record.** The record is cleared only by a destroy that raises
   no `DestroyFailed`. If the container, volume or network step fails, the record survives, and
   a retried `destroy(vm)` still spares the foreign holder. The retry may come from the same
   object or a fresh one, and may follow more than one failure. After a successful retry the
   slot's network and volume are gone and the foreign holder is unchanged.
4. `ruff check src/subagent/vm.py` is clean. The test runs the `ruff` next to the test
   interpreter or on PATH, and skips with a reason if neither exists.

## Files

- `conftest.py`: re-exports the `tests/p3_bind_r5` fixtures. That includes the autouse r3 fake
  CLI with labels and the real inspect shape, `seed_foreign`, `on_holder_inspect`,
  `on_holder_run` and `inspect_error`.
- `test_r6_conflict_record.py`: the tests. Each test uses its own slot token, because the
  record is process-wide.

Run: `.venv/bin/python -m pytest -q tests/p3_bind_r6`.
Expected on e283f6f: 27 failed, 3 passed. The 3 that pass:
- the ruff check (finding 3 is not a defect);
- the empty-slot gate guard;
- the vanished-foreign `holder_failed` test. It needs the record of item 1 before it can fail;
  it guards the fix's clearing step.

A reference fix held outside the worktree passes r6 and every earlier suite.
