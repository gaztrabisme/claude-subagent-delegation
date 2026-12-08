# TCR-SMOKE1-R2-1: a spoof probe that could not bind is NOT TESTABLE, not PASS

Writer: Claude Opus (test writer for SMOKE-1; built neither ffba839 nor any script change).

## Conflict

Round 2 requires `classify_spoof` to return `NOT TESTABLE` for `error:EADDRNOTAVAIL`
(the spoofed source address could not be bound, so no packet left). Locked round 1 says
the opposite:

- `tests/smoke1/test_probe_verdicts.py::test_spoof_blocked_passes[error:EADDRNOTAVAIL]`
  asserts `classify_spoof('some ip noise\n{"result":"error:EADDRNOTAVAIL","got":""}\n') == "PASS"`.
- `tests/smoke1/SPEC.md`, section `classify_spoof`, rule 1: "`result == "connected"` ->
  `FAIL`; anything else -> `PASS`."

No other locked assertion conflicts. The other two parameters of that test (`timeout`,
`error:ENETUNREACH`) stay PASS under round 2.

## Minimal change

1. `tests/smoke1/test_probe_verdicts.py`: in the `@pytest.mark.parametrize` of
   `test_spoof_blocked_passes`, replace `"error:EADDRNOTAVAIL"` with `"error:EHOSTUNREACH"`.
   (The EADDRNOTAVAIL case is asserted NOT TESTABLE in
   `tests/smoke1_r2/test_r2_verdicts.py::test_spoof_other_errors_not_testable`.)
2. `tests/smoke1/SPEC.md`: replace "`result == "connected"` -> `FAIL`; anything else ->
   `PASS`." with "verdict per `tests/smoke1_r2/SPEC.md` section 1 (PASS only for
   `timeout`, `error:ENETUNREACH`, `error:EHOSTUNREACH`)."
3. `tests/smoke1/gates/SMOKE1.LOCK.txt`: refresh the two sha256 lines; `# tests: 95` is
   unchanged (the test keeps three parameters).

## Class: fail-closed

The changed assertion demands the same or safer behaviour: one input moves from PASS to
NOT TESTABLE, and PASS is never widened. The worst case is a live run that reports a
spoof probe NOT TESTABLE when it was in fact blocked, which the live canary table shows
openly (NOT TESTABLE rows are counted and listed, never merged into PASS). The replacement
parameter `error:EHOSTUNREACH` keeps the test at three PASS cases, all on the round-2
allowlist, so nothing that passed before is left untested.

## Compensating check

`tests/smoke1_r2/test_r2_verdicts.py::test_spoof_other_errors_not_testable[error:EADDRNOTAVAIL]`
(new, locked in `gates/SMOKE1-R2.LOCK.txt`) pins the new behaviour; and the next live
canary run on `subagent-claude:v1` / `node:22-alpine` must show every SUPP 9 row as PASS
only with an observed `timeout`, `error:ENETUNREACH` or `error:EHOSTUNREACH`.

Until the TCR is applied, `tests/smoke1` and `tests/smoke1_r2` cannot both be green: a
builder meeting round 2 fails exactly
`tests/smoke1/test_probe_verdicts.py::test_spoof_blocked_passes[error:EADDRNOTAVAIL]`.
