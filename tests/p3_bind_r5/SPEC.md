# P3-BIND r5: a refused holder survives cleanup; the holder passes the spawn gates

Source: wiki/status/p2-canary/REVIEW-P3BIND-neon.md (findings 1-5) and REVIEW-P3BIND-qwen4.md
(findings 1-3), both reviewing 2b6a476. Every earlier SPEC (`tests/p3_bind`, `_r2`, `_r3`, `_r4`)
still holds. r5 adds the items below.

## 1. A refused holder survives destroy and the run's cleanup (blocker)

Defect: when `ensure_gateway` raises `holder_conflict`, the caller's cleanup calls `destroy(vm)`.
That is `runs.py`'s `finally:` or `session()`. `destroy` sweeps `subagent-hold-<slot>` by name
with `kill`, `stop` and `rm -f`, so it removes the foreign container that `ensure_gateway`
refused to touch.

Required:

- **Conflict record.** When `ensure_gateway` raises `holder_conflict` for a slot allocation, the
  process records it. The record is keyed by the allocation, `(vm.slot, vm.slot_token)`. It is
  process-wide, not per backend object and not per `VmSlot` object.
  - A fresh backend object in the same process honours it.
  - An equal copy honours it too, such as `dataclasses.replace(vm)`, which `runs.py` uses for
    verify.
  - A later successful `ensure_gateway` for the same allocation clears it (the name was freed
    and our holder now runs).
  - `destroy` of that allocation clears it.
- **destroy of a recorded allocation.** `destroy` inspects the holder name and:
  - removes it only if the inspect proves our exact label (`subagent.holder=<slot>`);
  - otherwise leaves it untouched: no `kill`, `stop`, `rm` or `delete` naming it. That covers no
    label, another label or slot, and an inspect that failed or was unreadable.

  A holder that is left is in neither `report.removed` nor `report.failed`. `destroy` does not
  raise `DestroyFailed` because of it, so the original `holder_conflict` reaches the caller
  (`session()` must not mask it). The slot's own containers, volume and network are still
  destroyed as before.
- **destroy of an unrecorded allocation** is unchanged: it sweeps by name, as the locked
  `tests/p3_bind/test_holder.py::test_destroy_finds_a_holder_left_by_an_earlier_process`
  requires. A fresh backend object in another process has no record and therefore sweeps by
  name. That is a residual (below).
- **Through runs.py.** A foreign container named `subagent-hold-1` (on another network) exists
  before the run. The run must end `FAILED` with `holder_conflict` in its error. The proxy is
  never built, no worker runs, the foreign container is unchanged and never named in a
  kill/stop/rm/delete, and the slot network and volume are gone.
- **Scope.** A conflict on one slot does not spare another slot's holder. A new allocation of
  the slot (another token, after the old one was destroyed) is swept normally.

## 2. The holder passes the spawn gates (major)

Before any holder `run`, `ensure_gateway` applies the same gates as every other spawn:
- `_check_image_ref(vm.image_tag)` → `image_ref_unsafe`;
- the image lock (`_image_lock`, then the tag must be in it, then `_image_gate`) →
  `lock_invalid`, `image_unlocked`, `image_missing`, `image_digest_mismatch`;
- `_network_gate(vm)` → `network_missing`, `network_not_internal`, `subnet_mismatch`,
  `gateway_mismatch`.

A refusal raises the gate's own `SpawnRefused` with that exact reason; it is not rewrapped.
No holder `run` call is made and no holder is left running. `bridge_proxy` then builds nothing.
The tests check that the gate's `image inspect` and `network inspect` happen after the slot's
`network/volume create` and before the holder `run`.

The adoption fast path (a running holder proven ours) may skip the gates. A stopped owned holder
whose image now fails the gate is not re-run; whether it is removed first is not specified.

## 3. A non-zero `run -d` that leaves our own stopped holder (major)

If `run -d` exits non-zero (the code is not None) and the reconciling inspect finds our
exact-label holder not running (`stopped` or `created`), the call removes it and raises
`holder_failed`, not `holder_conflict`, the same as the raised-run case of r4 item 3. Through
runs.py, the run fails with `holder_failed` and leaves nothing. A same-name container without our
label still gives `holder_conflict`, untouched.

## 4. Minors

a. `container inspect` of the holder counts only as a JSON **list** whose first element is an
   object (r2 SPEC item 1). A bare object, even one with our label and state `running`, is never
   adopted. A holder that never reads as a list row after its run ends in `holder_failed` and is
   removed. That holder is ours: its run returned 0.
b. Cancellation is re-checked after the per-name holder lock is taken. A caller that passed the
   entry check and waited on the lock while `cancel()` landed raises `IsolationError` reason
   `cancelled`. After the cancel it issues no `run`, `rm`, `kill` or `stop`. The test observes
   this through `_check_cancelled` and `_run_cli` on the backend object.
c. During reconciliation after a failed or raised `run -d`, an inspect that raises
   (`timeout`, `cli_failed`) or prints output that is not a JSON list of objects (garbage,
   empty, a bare object) is not "no container". Ownership is unproven, so the call removes
   nothing, raises `holder_conflict` and records the conflict (item 1). A non-zero inspect exit
   still means "not found", as the real CLI reports.
   `destroy` later re-inspects the holder:
   - if it now proves our label, it removes it;
   - if that inspect also fails, it leaves the container.

## Not in scope (residuals)

- A different process has no conflict record. Its `destroy` of the same allocation sweeps by
  name, as the locked `tests/p3_bind` suite requires, because the shared fake prints no labels.
  Closing that needs a test change request against `tests/p3_bind` or a persisted record.
- The cross-process replace race (r4) and the hardening re-check on adoption (r3/r4) stay open.

## Files

- `conftest.py`: imports the r4/r3 fixtures, including the autouse r3 fake CLI, and the
  `tests/p3_bind` lane fixtures (real `bridge_proxy`, stubbed `BridgeProxy` class). It adds
  `seed_foreign` (foreign holder on network `default`), `on_holder_inspect` (hook on the
  holder's container inspect) and `inspect_error`.
- `test_conflict_cleanup.py`: item 1 (runs.py, `session()`, `destroy`) and the cleanup side of
  item 4c.
- `test_gates_and_failures.py`: items 2, 3, 4a and 4b.

Run: `.venv/bin/python -m pytest -q tests/p3_bind_r5 tests/p3_bind_r4 tests/p3_bind_r3 tests/p3_bind tests/p3_bind_r2`.
Expected on 2b6a476: 40 of the 43 r5 tests fail. The 3 that pass are guard tests:
- a retry after the name is freed, then destroy, removes our holder;
- a new allocation of the slot is swept normally;
- a non-zero run on a foreign stopped container is still a conflict. The earlier 148 pass. A reference fix held outside the worktree passes all five
suites.
