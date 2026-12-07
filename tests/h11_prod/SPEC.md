# H11-PROD: acceptance tests for the production graph path

Source: `wiki/status/h11-lift/DECISION-OPTIONS.md`, Option A, items 1 to 4. These tests describe behaviour that
exists on `fuse` today; they change nothing under `src/` or `scripts/` and edit no locked test. A fresh folder,
written by a non-builder, so no test change request applies.

Success criterion: our own packages run as graph runs in real mode, started on the operator's decision, with the
budget, CG-1, envelope, GW-1 and redaction gates still enforced. The H11 bar was only ever on the two harness
entries (`orchestrate.py --dispatch real`, `run_demo.py --dispatcher registry`); `subagent graph worker` defaults to
`--dispatcher registry` (`graph/cli.py`, `run_registry_worker`) and has no bar.

Offline. No Temporal server, no network, no real CLI. `test_budget_resume.py` imports the Temporal activity module,
so it needs the graph extra installed (`uv sync --group dev --extra graph`); without it collection fails, it does
not skip.

## Method

Every security assertion first asserts that a child was (or, for a refusal, was not) started: `Rig.spawns()` is the
list of process-factory calls (claude, antigravity) or the invocations the fake `dsh` binary recorded. A check on a
child's env, argv or output cannot pass for lack of a child. Refusal tests use a stub CLI that writes a marker file
when run, and assert the marker is absent.

## Item 1: `graph worker` default (test_worker_cli.py)

- The parser default is `--dispatcher registry`; the only choices are `registry` and `fake`; `--dispatcher real` is
  a parse error (no such mode exists to bar).
- `_worker` with the default builds the registry worker (`run_registry_worker`, patched through a stub
  `subagent.graph.worker` module) with this process's settings, and refuses nothing. The parent's resolved
  `--address/--state-dir/--task-queue-prefix/--max-tasks` reach it.
- `fake` needs `--fake-script` and never builds a registry. Without the graph extra the failure is an install hint.

## Item 2: RegistryDispatcher over a real Registry with fake spawns

Drivers: claude, dsh (via `tests/fakes/fake_dsh.py`), antigravity (shipped examples); codex and grok for CG-1.

- test_cg1_refusal.py: codex and grok are refused (status failed or lane_refused, the text names the container
  lane, stub CLI never started, no run created); the production `UNCONTAINED_REFUSED` value is pinned; a claude lane
  in the same wiring does spawn (control); a refused lane does not fall back (`fallback="none"`).
- test_envelope.py: a lane over its envelope reserve is `lane_refused`, spawned == [], hop code `envelope`; just
  under the line it runs with exactly one spawn and no envelope record. All three drivers.
- test_workspace.py: a symlinked workspace gives a canonical `agent.workspace` and spawn cwd; the symlink spelling
  appears in no argv entry or environment value; the canonical path is in the sandbox profile (not dsh, whose
  wrapper the fake strips).
- test_redaction.py (claude and dsh): the provider key in the child's final text, in a failing child's error, and in
  the trace; the dsh `api_key_env` to `DEEPSEEK_API_KEY` mapping; an `api_key = "..."` literal.
- test_child_env.py (all three drivers): the child environment holds only allowlisted names (base set, `LC_*`, the
  per-agent egress proxy, the test passthrough `FAKE_*`, and the driver's documented set); no parent secret
  (`AWS_*`, `GH_TOKEN`, `*_PASSWORD`, another provider's key) and no unlisted plain variable is inherited; the only
  KEY/TOKEN/SECRET/PASSWORD-named variable is the provider's own and carries its key.

## Item 3: budget and admission (test_budget_resume.py)

Real `Store`, `Ledger`, `Journal`, `Admission` (SQLite) and the real `bind(ctx)` activities, called as the worker
calls them (`admit`, `run_task`), over a `RegistryDispatcher` wrapped in a call counter.

- An estimate over the account cap is refused at admission and never dispatched; `run_task` on the released attempt
  returns interrupted with no spawn.
- Inside the cap: one spawn, journal `settled`, spent equals the reservation, reserved returns to zero.
- Restart: a second worker (new store connection, new registry) replays a settled task (`replayed`) with zero
  dispatcher calls and no second charge; a finished but unsettled task settles without a child; a dispatched task
  whose worker is dead is interrupted, charged its reservation and not re-run. The journal survives a new Store.

## Item 4: guard (test_no_real_mode_bar.py)

A scan of every module under `src/subagent/graph` (AST) for the names the harness bars use (`real_barred`,
`REAL_BAR`, "real mode is barred", `opt in`, `unbar`, "until package") and for opt-in shapes (an argparse option
or `dest`, or an environment variable name, matching real/unbar/allow/enable/force/override/bypass/unlock/lift/
opt-in/danger/unsafe/live). The expected set is empty (`KNOWN_SITES`). Non-vacuity: the scanner is run on samples
of each shape and must flag them, and on ordinary code (`os.path.realpath`) and must not. The worker command's
option set and the package's environment reads (`TEMPORAL_BIN` only) are pinned. A change that adds a bar or opt-in
fails the test; recording it in `KNOWN_SITES` requires a test change request, which requires its own tests.

## Not covered

The scale-gate and live-demo harnesses (they stay barred, own package N3g); the first real-lane graph run
(resume after interruption and orchestrator share on real lanes, M-06); the Temporal workflow itself (needs a
server); codex and grok envelope/redaction/env (refused before any child exists).
