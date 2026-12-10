# AWAIT-DONE contract

Reader: the builder and reviewers of the await-done change.

## Problem

The orchestrator learns that a delegated run finished only through the MCP `await` tool, which blocks its whole turn (up to an hour). The client does not move long MCP calls to the background, so the orchestrator stalls. The only durable completion signal today is the `"kind": "run"` trace record.

## Contract

1. **Completion file.** When a run reaches a final state the server writes `<session_root>/done/<run_id>.json` holding the public run view that `await` returns (`state`, `finish_reason`, `usage`, `verification`, `result`, `error`, `run_id`, `agent_id`). The write is atomic: a temp file in the same directory, then `os.replace` onto the final name; a reader never sees a partial file and the final name is replaced once. Credentials never appear (the view is already redacted by the run). Exactly one file per run, written after the trace `run` record, for every final state: `completed`, `completed_unverified`, `failed` (including `finish_reason` `timeout`), `cancelled`. The `done/` directory holds only `<run_id>.json` files once writes finish.
2. **`done_file` field.** `delegate`, `continue` and `await` responses carry `done_file`: the absolute path of that run's completion file, whether or not the run has finished (the file may not exist yet).
3. **`subagent wait-run RUN_ID [--timeout SECONDS] [--json]`.** Polls for the file (config is loaded as other commands do, to find `session_root`; no server is needed), prints the view (`--json`: the JSON object alone on stdout), and exits 0 when the state is `completed`, 1 for any other final state, 124 when `--timeout` elapses first. It works from a separate process, so the orchestrator can run it as a background shell job that notifies on exit.
4. **Server instructions.** `SERVER_INSTRUCTIONS` no longer says to ALWAYS call await with a long wait. It says to start `subagent wait-run <run_id>` (or a shell wait on `done_file`) in the background where the client supports background shell jobs, and to use `await` with a short `wait_seconds` otherwise.
5. **Trace schema** is unchanged (`tests/test_trace_schema.py`).

## Acceptance tests

`tests/await_done/` (offline; fake child processes). Locked by `gates/AWAIT-DONE.LOCK.txt`.

## Not pinned

- Exact plain-text format of `wait-run` without `--json` (only that it contains the state).
- Poll interval, temp file name, and `done_file` for runs whose agent was archived.
- Cancelled runs through `Agent.close()` write no trace record today; the ordering test covers a normally finished run only.
- `wait-run` on a partially written or unparsable file is unspecified (atomic write makes it unreachable).
