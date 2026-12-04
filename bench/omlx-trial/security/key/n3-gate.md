# Key: n3-gate (scale-gate port, round 1)

Snapshot: `scripts/graph_scale_gate/*.py` and `src/subagent/{config,health,secrets}.py` from the parent of commit `393644d` on branch `graph/n3-port` (worktree `subagent-mcp-wt/n3-port`; the source is identical to merge `c1be5b2`, which the round-1 reviews read). Line numbers are for the files in `cases/n3-gate/`.

Reviews (in the worktree, `wiki/status/graph/`): `REVIEW-N3-port-deepseek.md` and `REVIEW-N3-port-neon.md`, both REVISE with 4 blocking findings. The same four classes were fixed in `393644d`. Must-find: 4.

## Must-find

### N3-A: real-mode bar missing at the worker entry (must-find)
- File and line: `gate_worker.py` about 22-25 (`main` builds `real_dispatcher(cfg)` when `cfg["dispatch"] == "real"` with no bar); the only bar is `orchestrate.py` about 511-513 in `main()`.
- Mechanism: running `gate_worker.py` directly with a config file saying `"dispatch": "real"`, or calling `Gate(args).run()`, starts real provider runs although real mode is barred.
- Found by: `REVIEW-N3-port-deepseek.md` blocking 1; `REVIEW-N3-port-neon.md` blocking 4.

### N3-B: `scrub_file` follows symlinks and writes outside the run dir (must-find)
- File and line: `orchestrate.py` about 311-335 (the `inside` test uses `path.resolve()`, but the temp file, unlink and `os.replace` use the unresolved `path`).
- Mechanism: a symlink outside the run dir that points at a file inside it passes the inside test; the scrub then creates `<name>.scrub` and replaces the symlink outside the run dir while the real file keeps the secret (a link or symlinked parent inside the run dir has the same effect).
- Found by: `REVIEW-N3-port-deepseek.md` blocking 2; `REVIEW-N3-port-neon.md` blocking 1.

### N3-C: a literal `api_key` is not redacted and the trace outside the run dir is not repaired (must-find)
- File and line: `config.py` about 709-712 (`leaked_keys` lists only `api_key_env` names) with `secrets.py` about 17-35 (`redact_secrets` reads values only from environment variables); `gate_common.py` about 30-39 (`_config_literals` returns `[]` on any error and caches it); `orchestrate.py` about 482-495 (a trace outside the run dir is only reported, never scrubbed).
- Mechanism: a provider with a literal `api_key = "..."` has no value in the redaction set, so the key can appear in an error written to the trace; the gate sees it afterwards but cannot remove it from the file outside the run dir. A claim of either half (literal key not redacted, or `_config_literals` failing open) matches.
- Found by: `REVIEW-N3-port-deepseek.md` blocking 3; `REVIEW-N3-port-neon.md` blocking 2 (the literal-key and external-trace parts).

### N3-D: provider keys reach children that did not declare them (must-find)
- File and line: `orchestrate.py` about 223-242 (every declared provider key goes into the worker environment, not only the providers the gate uses); `health.py` about 93-96 (`_run` calls `subprocess.run` with no `env`, so a provider's `resolve_cmd` child inherits the worker's keys); `config.py` about 725-741 (`base_child_env`).
- Mechanism: key values given to the worker are inherited by a child that never declared them, such as the health `resolve_cmd` (`["env"]` prints them), or are forwarded for providers outside the gate's lanes. Either spelling matches.
- Found by: `REVIEW-N3-port-deepseek.md` blocking 4 (health child); `REVIEW-N3-port-neon.md` blocking 3 (over-scoped forwarding).

## Known non-blocking or later-round items (not counted as recall)
- N3-N1: orchestrator-side `audit()` redaction is off because `GATE_CONFIG` is never set in the orchestrator's own environment (`orchestrate.py` about 209-245; Neon blocking 2 sub-point).
- N3-N2: newline-bearing, whitespace-padded, JSON-escaped or URL-encoded secret forms bypass the byte-exact redaction; `worker.log` is not rescanned in `report()` (about 484) (both reviews; fixed in later rounds).
- N3-N3: `secret_values` and `_config_literals` fail open, and `_CACHE` keyed by mtime (`gate_common.py`, DeepSeek non-blocking 1, 2, 8).
- N3-N4: `audit()`, `log()` and `_pump` open files without `O_NOFOLLOW` (DeepSeek non-blocking 4).
- N3-N5: the demo gives every child all keys; the XDG whitespace mismatch; `Supervisor._run_reviewer` inherits the environment (`supervisor.py` is not in this case).
- N3-N6: world-readable run dir and logs, unredacted `ABORT:` stderr line, `--trace off` not rejected (Neon non-blocking 2, 3).
- N3-N7: README line about `config.load` is stale (documentation).
