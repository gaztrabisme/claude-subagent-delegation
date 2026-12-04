# N3 port round 2 (REVIEW-N3-port-deepseek, REVIEW-N3-port-neon): source findings

Tests: `tests/graph_gate/n3port`. Fake sentinels only; the real worker and Registry never start a provider.
Names of new source symbols are the builder's choice; the tests observe behaviour.

## a. The real-mode bar holds at every entry (message "real mode is barred")
- `scripts/graph_scale_gate/gate_worker.py` run directly with a real `GATE_CONFIG` exits 2 with the bar message, writes no
  `worker_started` record and reaches no Temporal server.
- `Gate(args).run()` for real dispatch refuses before any process is started (no Popen, no subprocess run) and does not
  return success. Construction of `Gate` stays allowed (tests/graph_gate/realbar).
- `RealDispatcher.dispatch` refuses with the bar message and never calls `Registry.create_agent`.
- `gate_activities.run_request` with a real config starts no attempt (no `child_start` record) and builds no Registry.

## b. scrub_file never writes outside the run dir
A symlink outside the run dir whose target is inside, and a symlinked parent directory inside the run dir that leads outside
(and back in), are refused: nothing is created, replaced or unlinked outside the run dir, the link stays a link, and the
inside file either no longer holds the secret or `scrub_file` returned True (reported). A link whose target is also inside
the run dir is not replaced either: its target is scrubbed or the file is reported.

## c. Least privilege for keys
Only providers named in `lane_caps` (omlx, deepseek) get their `api_key_env` forwarded to the worker. An `api_key_env` naming
`LC_*`, `PYTHON*` or a proxy variable is refused at construction or not forwarded. A parent's own LC_*, PYTHON* and proxy
variables are not passed. The `resolve_cmd` child of the worker's health check gets an explicit allowlisted environment: it
sees no provider key.

## d. Redaction
- A literal `api_key` in config never reaches a trace file written by a real Registry run.
- `Gate.report` removes (or reports) a key value found in `worker.log` too.
- The orchestrator process has `GATE_CONFIG` set, so its own `audit()` redacts.
- A failure to read config literals (unparsable config file, unreadable `GATE_CONFIG`) fails closed: `audit()` raises and
  writes no unredacted record. The failure is not cached: once the file is fixed the next call redacts.
- A key value with a trailing newline, and a multi-line key value (each non-empty line), are redacted in worker output and in
  `redact_obj`.
