# P3-BIND r3: `ensure_gateway` touches only a holder it can prove it owns

Defect (wiki/status/p2-canary/REVIEW-P3BIND-R2-deepseek.md, finding 1, with the cross-object part
of finding 3): the only ownership signal in 1c0f073 is `self._holders`, an in-memory set. A fresh
backend object (a restart, another process, a direct `bridge_proxy` caller) treats a running
`subagent-hold-<slot>` as foreign and runs `container rm -f` (then `kill`/`stop`) on it before its
own `run -d`; the failure path repeats that removal. A container the tool did not create, or the
live holder of another run on the slot, is destroyed.

## Required behaviour

1. **Ownership label.** Every holder is created with the label `subagent.holder=<slot>`, where
   `<slot>` is `str(vm.slot)` (decimal, no padding): `--label subagent.holder=<slot>` (or
   `-l ...` / `--label=...`) in the `run -d` argv. Other labels may be added. The real CLI
   reports labels as the object `configuration.labels` in `container inspect`; the r3 fake
   prints them there.
2. **Proof of ownership.** A container named `subagent-hold-<slot>` is owned only when its
   inspected `configuration.labels` holds the key `subagent.holder` (exact case) with the value
   exactly `str(vm.slot)`. A missing labels object, other keys, another slot, an empty, padded
   or space-suffixed value are not proof. Within one backend object, a holder that object
   created and verified in an earlier `ensure_gateway` (the existing in-memory record) also
   counts: the locked `tests/p3_bind` suite runs on the shared fake, whose `inspect` carries no
   labels, and needs that.
3. **A running container before the call.** `ensure_gateway` never runs `kill`, `stop`, `rm`
   or `delete` on a container that was running before the call unless it is owned (item 2).
   - Running and owned: adopted. No `run`, no removal; the call returns. A fresh backend
     object adopts the holder another object or process made. `bridge_proxy` then builds the
     proxy.
   - Running and not owned: left exactly as it was. `ensure_gateway` raises `IsolationError`
     with reason exactly `holder_conflict`; `bridge_proxy` builds nothing. This holds on the
     backend object that will later use the slot too (it never made that container). Once the
     name is free, a retry succeeds.
4. **Failure path.** Cleanup removes only a container this call created (its `run -d`
   succeeded). If `run -d` fails because the name is taken (for example a container appeared
   between the pre-check and the run), the existing container is not removed, killed or
   stopped; the call raises `IsolationError` (`holder_conflict`, or `holder_failed`), unless
   that container is owned and running, in which case adopting it is allowed. A failure with
   nothing created still ends in `holder_failed` with no holder left (locked `tests/p3_bind`).
   Two concurrent `ensure_gateway` calls on one slot (same object or two objects) both return,
   leave one running labelled holder, and neither removes a holder after it was run
   (finding 3; a per-slot lock plus adopt-on-conflict satisfies it).
5. **A holder that is not running.** An owned one is replaced (removed and re-run), as in the
   locked `tests/p3_bind/SPEC.md` item 1, including from a fresh backend object. Decision for
   an unowned not-running container (`stopped`, `created`): it is **refused, not removed**.
   It stays exactly as it was and `ensure_gateway` raises `IsolationError` reason
   `holder_conflict`. Reason: a stopped container with our name may be an operator's or
   another tool's, and removing it is destructive; the stricter reading applies.
   A `run -d` attempt is not destructive and is not forbidden in these cases: the locked
   `tests/p3_bind_r2` suite scripts unlabelled pre-check rows over an empty fake and expects a
   run, so the code may let `run -d` be the exclusivity check and raise on its name conflict.
6. **`destroy` is unchanged.** It still removes the slot's holder by name, from any backend
   object, with the volume and the network (locked `tests/p3_bind`). r3 adds only that a fresh
   object's `destroy` removes an owned or adopted holder.

## Not in scope (open for a later round)

- Finding 2 (re-verifying the adopted holder's hardening: `readOnly`, `capDrop`, `capAdd`,
  user, image, networks). The r3 fake reports `readOnly`, `capDrop`, `capAdd`, `image.reference`,
  `networks` and `initProcess.arguments` for containers it ran, but no test here requires the
  check. A later round adds tests in a fresh folder (no unlock needed).
- Same-object thread safety beyond what item 4's concurrency test shows.

## Files

- `fake_container_r3.py`: loads `tests/fakes/fake_container` unchanged and overrides only
  `run`/`create` (store labels and hardening fields) and container `inspect` (real 1.7.1 shape:
  top-level `id`, `configuration.labels`, `status.state`). All other calls, including the
  `calls.jsonl` record of `kill`/`stop`/`rm`, are the shared fake's.
- `conftest.py`: an autouse fixture points the shared fixture's `container` wrapper at the r3
  fake; helpers `seed` (a pre-existing same-name container), `fresh` (a second backend object),
  `destructive_calls`, `InspectBarrier` (holds both callers at their first holder `inspect`).
- `test_holder_ownership.py`: the tests.

The shared fakes and the locked `tests/p3_bind`, `tests/p3_bind_r2` suites are not edited.

Run: `.venv/bin/python -m pytest -q tests/p3_bind_r3 tests/p3_bind tests/p3_bind_r2`.
Expected on 1c0f073: r3 fails (no label in the run argv; the running/stopped foreign container
is force-removed instead of a `holder_conflict`; the concurrent loser removes the winner's
holder); 4 guard tests pass there. The locked suites pass. A scratch reference implementation
(label, label-or-memory ownership, `run -d` as exclusivity check, adopt-on-conflict, per-object
lock) passed all 114 tests of the three suites, so the suite is satisfiable.
