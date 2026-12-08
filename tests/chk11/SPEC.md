# CHK11-FIX: finish-line check 11 (full suite and `ruff check src tests` pass)

Written by a non-builder before the fix. Locked by `gates/CHK11.LOCK.txt`; changes go through a test change
request. Offline: no network, no real CLI. Key values are built at runtime from obviously fake parts.

## a. Placeholder literals are not secrets (test_literal_keys.py)

Coordinator decision: a literal `api_key` is redacted only when it could be a real key, at least 12 characters
after stripping. Shorter literals are placeholders.

- With tests/conftest.py's default providers (gpubox carries `api_key = "local"`), "local" is in neither
  `settings.leaked_keys` nor `settings.leaked_keys.literals`, and `redact_secrets` leaves "local",
  "localhost" and `{"local": true}` text unchanged. The check is on `leaked_keys` itself because it feeds every
  consumer (Run.redact_keys, the trace's `literals`, the lane-status store), not only `redact_secrets`.
- For each placeholder `local`, `none`, `dummy`, `sk-x` and an 11-character value (the boundary), given as the
  run provider's literal with its env variable unset: it is not in `leaked_keys.literals`, plain text holding
  it is not changed, and a native run (fake native driver, real Registry) keeps `extra`, `human_action`,
  `plan_id`, `verification.output_tail` and the task text intact in `detail()` and `summary()`, with no
  "[REDACTED]" marker anywhere in them.
- The exact shapes from the failing `test_native_completed_unverified_kept`: `{"endpoint": "local"}`,
  `http://localhost:8000` and `"local": true` survive in `detail()` and `summary()`.

## b. A literal of 12 or more characters stays redacted (test_literal_keys.py)

Lengths 12 (the boundary) and 34. The literal is in `leaked_keys.literals` and is redacted from plain text.
Through the production `RegistryDispatcher`, a failed native snapshot carrying the literal in `error`,
`error_detail`, `human_action`, `extra` and `result` leaves no whole key and no 12-character prefix on any
surface tests/h11_prod_r3 checks: `run.error`, `run.error_detail`, `detail()`, `summary()`, `native_outcome`,
`final_response`, `result_text`, `repr(run)`, the transcript and `TaskOutcome`. Non-vacuous: the key is asserted
in the snapshot, the run is asserted failed with "service rejected key" and "[REDACTED]" in `run.error`.

## c. Environment keys are unchanged (test_literal_keys.py)

A key in `GLM_API_KEY` (named by the run provider's `api_key_env`) of length `secrets.MIN_SECRET` (read at run
time, 4 on c40766b), MIN_SECRET+1, 11, 12 and 30: `GLM_API_KEY` is in `leaked_keys`, the value is redacted from
plain text, and it is absent from every surface in b, with "[REDACTED]" in `run.error` and `TaskOutcome.error`.
The 12-character rule must not be applied to environment keys.

## d. The g1t amount scan passes (test_lint_and_scan.py)

- Runs `tests/g1t/test_scan.py` in a subprocess (the scan is not duplicated); it must exit 0.
- `_offpeak_multiplier` in `src/subagent/telemetry/cost.py` makes no raw `float(...)` call and calls at least
  one function defined in `src/subagent/amounts.py` (imported by name from `amounts`, or as an attribute of an
  imported `amounts` module). Its behaviour (bool, string, NaN, inf, 0, negative and above-1 rejected) is pinned
  by the existing locked `tests/cost_offpeak*` suites, which this folder relies on and does not repeat.

## e. Ruff (test_lint_and_scan.py)

- `ruff check --no-cache src tests` from the repository root exits 0 (ruff from the environment's `ruff` module,
  else from PATH; skipped with a reason if neither exists).
- `pyproject.toml`: `[tool.ruff.lint.per-file-ignores]` has the key
  `tests/cost_offpeak_r2/test_cost_offpeak_r2.py` with value exactly `["F401"]`; F401 is not in the global
  `ignore`; no other entry that lists F401 matches that file or names `cost_offpeak`; `tests/*` stays
  `["E501"]`.

## f. tests/test_provider_hooks.py passes unchanged (test_lint_and_scan.py)

Run in a subprocess (`python -m pytest -q tests/test_provider_hooks.py`) so this folder fails on its own if the
file still fails. That file is not edited; the lock on it is the repository's existing state.

## Expected on c40766b

17 of 31 fail: all of a (12: one default-config test, 5 plain-text placeholder tests, 5 native-run placeholder
tests, the local/localhost/local-true test), d (2), e (2) and f (1). 14 pass: b (4) and c (10).

With a scratch reference fix outside the worktree (filter literals shorter than 12 out of
`Settings.leaked_keys`; `_offpeak_multiplier` reads through `read_amount` after its type check; SIM103 rewrite
in lane_status.py; the one per-file ignore) all 31 pass.
