# H11-PROD round 3: error paths and caps

Follows `tests/h11_prod/` and `tests/h11_prod_r2/` (both locked, untouched). Source: Neon's review of 127ef0f
(`wiki/status/h11-prod/REVIEW-H11PROD-neon.md`, findings 1 to 7; finding 8 is a signature note, not behaviour).
Offline, no src change. Same method: the key is in what the child or service emitted (asserted), the path under
test was reached (asserted), then the key and any 12-character run of it are absent from every surface.

## Caps decided on the raw file (test_caps.py, claude and dsh; finding 1 and 4)

- A key straddling the 16 KiB `test_change_request.md` clip (14, 20 and 26 of its characters inside the first
  16385) leaves no run of 12 or more key characters, from any offset, in `TaskOutcome.test_change_request`.
  Non-vacuous: the file holds the whole key, its first `visible` characters lie inside the read window, and the
  head of the file reaches the outcome. A key wholly inside the cap is redacted and the text kept (control).
- An over-64 KiB `result.json` (a small JSON object plus whitespace, so the clipped text still parses) is rejected
  (`result_json is None`) even though redaction would shrink the clipped text under the cap.
- A valid `result.json` just under the cap, holding a provider key shorter than the "[REDACTED]" marker 5900
  times, is not dropped when redaction lengthens it: it parses, `verdict` is kept, items read "[REDACTED]".

## Error paths (test_error_paths.py; findings 2, 3, 5, 6, 7)

Native outcomes exist only for service-style drivers (claude and dsh do not have the capability), so those tests
use a fake native driver through the real Registry and RegistryDispatcher.

- Native `error` and `error_detail` (finding 2): terminal failed snapshot, checked in `run.error`,
  `run.error_detail`, `detail()` and `TaskOutcome.error`; and a WORKING (human-wait) snapshot, where no finish pass
  exists to hide a source that stores the text raw.
- `native_outcome` and the fields copied into `summary()` and `detail()` (`human_action`, `extra`, `plan_id`, an
  unknown field) are redacted while non-secret fields survive (finding 6).
- A non-string native `result` does not raise and is redacted: a dict result is shown as text with "[REDACTED]",
  and int, list, float and bool results come through as their own text (finding 7).
- Non-native `is_error` text (finding 3): claude, read at the entry of `Agent._finish` (after ingest, before any
  finish-time pass) in `run.error`, `detail()` and `summary()`, then final surfaces and `TaskOutcome.error`; dsh
  through a failing child's stderr, final surfaces.
- `repr(run)` (finding 5) holds no key, with a configured literal key and an environment key, claude and dsh. It
  already holds on 127ef0f (the redaction set prints names, not values); the test pins it so a change cannot
  regress it.

Expected on 127ef0f: 15 fail (the caps tests, the native error, working-state, native_outcome and dict-result
tests, and the claude pre-finish error test); 7 pass (repr x2, dsh error, wholly-inside-cap, other non-string
results, the key-length guard). With a scratch reference fix outside the worktree (redact at ingest, `_redact_obj`
over the native snapshot and `detail()`, cap checked before redaction, whole `test_change_request.md` read before
redacting then clipped, `repr=False` on `redact_keys`) all 86 tests (52 + 12 + 22) pass.
