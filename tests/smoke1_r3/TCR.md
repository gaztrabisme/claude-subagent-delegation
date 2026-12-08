# TCR-SMOKE1-R3-1: a bare full-loss line with no transmitted count is NOT TESTABLE

Writer: Claude Opus (test writer for SMOKE-1; built none of ffba839, 6bb9bc0).

## Conflict

Round 3 rule 7 (`tests/smoke1_r3/SPEC.md`): PASS from ping statistics needs a
transmitted count that is present and > 0 as well as a loss of exactly 100. Locked round 2
asserts PASS for two lines that carry no transmitted count:

- `tests/smoke1_r2/test_r2_verdicts.py::test_icmp_decimal_full_loss_passes[100.0% packet loss]`
- `tests/smoke1_r2/test_r2_verdicts.py::test_icmp_decimal_full_loss_passes[100% packet loss]`

(each asserts `classify_icmp(raw) == "PASS"` and `classify_icmp(noreply(...)) == "PASS"`).
`tests/smoke1_r2/SPEC.md` section 2 says "exactly 100 (`100`, `100.0`) with no reply
evidence is `PASS`" without the transmitted condition.

No other locked assertion conflicts: every round-1 and round-2 PASS case for ping
statistics carries `N packets transmitted` with N > 0 and an exact 100 loss, and the
round-1 `Network unreachable` PASS cases are kept by round-3 rule 8.

## Minimal change

1. `tests/smoke1_r2/test_r2_verdicts.py`, the parametrize list of
   `test_icmp_decimal_full_loss_passes`: replace `"100.0% packet loss"` with
   `"1 packets transmitted, 0 received, 100.0% packet loss"` and `"100% packet loss"`
   with `"1 packets transmitted, 0 received, 100% packet loss"`. Test count unchanged.
2. `tests/smoke1_r2/SPEC.md` section 2: "exactly 100 (`100`, `100.0`) with no reply
   evidence is `PASS`" becomes "exactly 100 (`100`, `100.0`) with a transmitted count > 0
   and no reply evidence is `PASS` (see `tests/smoke1_r3/SPEC.md` rule 7)".
3. `tests/smoke1_r2/gates/SMOKE1-R2.LOCK.txt`: refresh the two sha256 lines;
   `# tests: 61` unchanged.

## Class: fail-closed

Two inputs move from PASS to NOT TESTABLE; no input gains PASS. Real ping always prints
the transmitted count on the same summary line as the loss (iputils, busybox, BSD/macOS),
and both harness paths capture that whole line (`tail -1`), so a lone loss figure only
appears when output was cut or mangled, which is exactly when the probe proves nothing.
The worst case is a false NOT TESTABLE, which the live table shows openly and never
counts as PASS.

## Compensating check

`tests/smoke1_r3/test_r3_icmp.py::test_full_loss_without_transmitted_count_not_testable`
(locked in `gates/SMOKE1-R3.LOCK.txt`) pins the new behaviour for `100%`, `100.0%`,
`100.00%` and `0 packets received, 100% packet loss`; the replacement parameters keep the
round-2 test covering decimal and integer full loss with a transmitted count. Live: the
next canary run on an image with ping must show every row-7 and SUPP 7 PASS with an
observed `N packets transmitted` (N > 0) and `100% packet loss` in the observed column.

## Pending from round 2

`TCR-SMOKE1-R2-1` (`tests/smoke1_r2/TCR.md`) is still unapplied: on 6bb9bc0,
`tests/smoke1/test_probe_verdicts.py::test_spoof_blocked_passes[error:EADDRNOTAVAIL]`
fails, as predicted. Both TCRs are fail-closed and independent.
