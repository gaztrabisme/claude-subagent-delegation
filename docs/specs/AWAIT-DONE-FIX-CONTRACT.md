# AWAIT-DONE-FIX contract

Reader: the builder and reviewers of the await-done fix. Extends `AWAIT-DONE-CONTRACT.md`.

Findings from the Hydrogen and Qwen4 reviews (`wiki/status/await-done/`) become requirements:

1. Every run that reaches `cancelled` gets exactly one done file: a run cancelled while working, a run cancelled before it starts (queued behind another), and any non-final run closed by `Agent.close()`.
2. `done_file_path` and `subagent wait-run` refuse a run id that is not a plain run id (no path separator, not empty, not `..`). Nothing outside `<session_root>/done/` is read. `wait-run` exits nonzero (not 0, not 124) with no traceback. Ids like `run-0123456789ab` work as before. The exception type and exact id pattern are not pinned.
3. `done/` is created 0700 and each done file is 0600 whatever the umask.
4. `wait-run` never shows a traceback and exits nonzero on an unreadable done file, a directory in its place, or valid JSON that is not an object. `--timeout` of `nan`, `inf` or a negative number is an argparse error (exit 2).
5. A failure while writing the done file (`os.replace` raising `OSError`, or resolving `session_root` raising `RuntimeError`) leaves the run's final state intact, still sets `run.done`, raises nothing to the caller, and leaves no `.tmp` file in `done/`.

Not pinned: the container-lane cancel path and the `join(timeout=8)` stuck-worker case (no offline fake reaches them).

Acceptance tests: `tests/await_done_fix/`, locked by `gates/AWAIT-DONE-FIX.LOCK.txt`.
