# P3-BIND r8: an inspect proves ownership only as one row for the inspected name

Source: wiki/status/p2-canary/REVIEW-P3BIND-R7-neon.md (findings 1-3) and REVIEW-P3BIND-R7-qwen4.md
(items 1 and 4 overlap), on 7e3ab4a. Every earlier SPEC still holds, r7 label-only ownership
included.

## Findings checked against 7e3ab4a

- **Neon 1 (several rows), confirmed.** `_holder_probe` checks only that `data` is a non-empty
  list whose first element is an object, then returns `data[0]`. Extra rows and trailing
  non-objects are ignored. If the first row carries our label, `destroy` removes
  `subagent-hold-<slot>`, and `ensure_gateway` adopts it.
- **Neon 2 (row for another name), confirmed.** Neither `_holder_probe` nor
  `_row_owned_by_label` compares the row's id with the inspected name. A row for another
  container that carries `subagent.holder=<slot>` therefore counts as ours.
- **Neon 3 (comment), confirmed.** The comment in `destroy` calls the conflict record "a second
  keep-guard", but `destroy` never reads it (`_conflict_recorded` has no caller). The comment
  should say the record plays no part. **No test asserts comment text.**
- **Not pinned: the lock across destroy.** `destroy` runs without `_holder_lock`, so there is a
  TOCTOU window between the probe and the rm. This stays a residual, as the coordinator ruled.

## Real inspect shape

The live 1.7.1 capture (wiki/status/p2-canary/P3-BIND-LIVE.md, and the r2 fixture taken from it)
is a list of one object. Its top-level `id` and its `configuration.id` both equal the container
name.

Both fakes print one row with `configuration.id` equal to the inspected name:
- the r3 fake prints both ids;
- the shared fake prints `configuration.id` only, with `configuration.labels` since TCR-R7-1.

Neither fake omits the id, so **no TCR is needed for the fakes**.

## Required behaviour

1. **Exactly one object.** The holder inspect counts as a row only when the output is a JSON
   list of exactly one element and that element is an object. Anything else is "unknown":
   - several rows, even identical ones;
   - our row followed by another row;
   - trailing `null`, string, list or empty object.
2. **The row is for the inspected name.** The row counts only when:
   - `configuration` is an object;
   - `configuration.id` is a string exactly equal to the inspected name (`subagent-hold-<slot>`:
     no case change, no padding);
   - and, if the row has a top-level `id`, that also equals the name.

   Anything else is "unknown": another holder's id, another name, no `configuration.id` (even
   when the top-level id is right), a numeric or null id, or a contradicting top-level id.
3. **Consequences.** These follow from earlier SPECs applied to "unknown".
   - **`destroy`** (r7): an unknown holder is kept. The destroy tests park it on network
     `default`, because a kept holder on the slot network would also stop the network from
     being deleted, which is reported as `DestroyFailed`. It is in `report.kept` with a non-empty
     reason, and in none of `removed`, `missing` or `failed`. No kill, stop, rm or delete
     names it, and destroy does not raise. The slot's network and volume are still removed.
   - **`ensure_gateway`** (r5 item 4c): with our labelled running holder on the name but an
     unknown inspect, the call does not adopt. `run -d` fails on the taken name, the reconcile
     is unknown too, and it raises `holder_conflict` with the container untouched.
4. **A correct row still counts as ours:**
   - the r3 fake's row;
   - a row in the live 1.7.1 shape;
   - the shared fake's row (one row, `configuration.id` set, labels per TCR-R7-1).

   `destroy` removes our holder in each case. A fresh backend object still adopts a correct
   running row without a run.

## Conflicts with earlier locked suites

None. A reference fix held outside the worktree requires one row, `configuration.id == name`,
and a matching top-level `id` when present. It passes every earlier suite that uses the
container backend, plus r7 and r8 (781 tests): tests/p2_isolation, `_r2`, `_r3`; tests/p3_driver, `_r2` to
`_r5`; tests/p3_bind and `_r2` to `_r7`. Every scripted inspect payload in those suites either
already carries `configuration.id` equal to the name (the r2 live-shape fixture) or is meant to
be unreadable.

## Files

- `conftest.py`: re-exports the r7 fixtures, including the autouse r3 fake and `tok`. It adds:
  - `rewrite_holder_inspect`, which reshapes the rows the fake really printed for the holder on
    one backend object;
  - `shared_cli`, which points `container` back at the shared fake.
- `test_r8_inspect_identity.py`: the tests.

Run: `.venv/bin/python -m pytest -q tests/p3_bind_r8`.
Expected on 7e3ab4a: 30 failed, 4 passed. The 4 that pass are the item-4 guards.
