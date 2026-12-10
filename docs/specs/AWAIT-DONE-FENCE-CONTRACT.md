# AWAIT-DONE-FENCE contract

Reader: the builder and reviewers of the round-4 fix. Extends `AWAIT-DONE-CLOSE-CONTRACT.md`;
source is the HIGH finding in `wiki/status/await-done/close-hydrogen-review.md`.

1. Once `run.done` is set, no field of the run changes: `detail()`, `usage`, `turn_log`,
   `pre_verify_result`, `state`, `finish_reason`, `error`, `verification_result`, `result_text`.
   This holds when `close()` (or a cancel) hits a worker still inside event ingest, attempt
   accounting or verification, and when that worker resumes later.
2. The done file and the one trace `run` record equal the run as it was when `done` was set, and
   no trace record for the run is added afterwards. One done file write reaches the final path.
3. A worker that exits within the join timeout after the kill is the one that finishes the run:
   the killed attempt's final usage is in the done file and the run's state is `cancelled`.
4. A worker that outlives the join timeout does not block `done`: the run gets `done` set, a done
   file with state `cancelled` and a non-null `finish_reason`. When that worker wakes, it writes
   nothing (no usage, state, turns, trace record or done file).

Not pinned: how the fence is built, or the goal-evaluation and distillation stages (verification
stands for the post-attempt stages).

Acceptance tests: `tests/await_done_fence/`, locked by `gates/AWAIT-DONE-FENCE.LOCK.txt`.
At 46ea401 all five fail: the worker overwrites `finish_reason` and `state`, adds usage and turns,
and appends transcript activity after `done`; close does not wait for the worker's accounting.
