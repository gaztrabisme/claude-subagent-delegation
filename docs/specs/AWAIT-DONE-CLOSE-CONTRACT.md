# AWAIT-DONE-CLOSE contract

Reader: the builder and reviewers of the close-race fix. Extends `AWAIT-DONE-FIX-CONTRACT.md`;
source is the HIGH finding in `wiki/status/await-done/fix-hydrogen-review.md`.

When `Agent.close()` and the worker thread both try to finish the same run:

1. Exactly one finisher gives the run its outcome. One done file write reaches the final path,
   and `state`, `finish_reason` and `error` are each set by one finisher only.
2. The done file, the trace `run` record (exactly one per run) and `run.detail()` agree on
   `state`, `finish_reason` and `error`.
3. A run finished by `close()` (working, queued, or held by a worker that outlives the join
   timeout) has state `cancelled` and a non-null `finish_reason` in both the done file and the
   trace record.
4. `run.done` is set only after the done file exists, whichever thread sets it.
5. After `run.done` is set, no finisher changes `state`, `error` or `finish_reason`.

Not pinned: the lock that provides this, and the container-lane cancel path.

Acceptance tests: `tests/await_done_close/`, locked by `gates/AWAIT-DONE-CLOSE.LOCK.txt`.
Two tests (`consistent_outcome`, `sets_each_final_field_once` under a forced overlap) already
pass on 647d611 because the second write overwrites the first; they stay as guards.
