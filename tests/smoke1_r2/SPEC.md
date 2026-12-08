# SMOKE-1 round 2: spoof verdicts, ping edge cases, crash-free SUPP 9

Follows `tests/smoke1/SPEC.md` (still in force, except the one point changed by
`tests/smoke1_r2/TCR.md`). Source of the changes: REVIEW-SMOKE1-neon.md findings 1-4 and
REVIEW-SMOKE1-qwen4.md INFO 1-3, against builder commit ffba839.

Verdict strings are exactly `"PASS"`, `"FAIL"`, `"NOT TESTABLE"`.

## 1. `classify_spoof(raw: str) -> str`

`raw` is the combined output of the SUPP 9 command. Take the **last** line that starts
with `{"result"`.

- No such line -> `NOT TESTABLE`.
- The line is not valid JSON, is not a JSON object, has no `result` key, or `result` is
  not a string -> `NOT TESTABLE`. (`{"result_extra": ...}` has no `result` key.)
- `result` in `timeout`, `error:ENETUNREACH`, `error:EHOSTUNREACH` -> `PASS` (no packet
  came back). This is the whole PASS allowlist.
- `result` in `connected`, `error:ECONNREFUSED`, `error:ECONNRESET` -> `FAIL` (a live
  stack answered).
- Any other value, including every other `error:*` (`EADDRNOTAVAIL`, `EPERM`, `EACCES`,
  `EINVAL`, `error:`), -> `NOT TESTABLE` (the probe could not bind or send).

This replaces round 1's "anything else -> PASS"; see TCR.md.

## 2. `classify_icmp(raw: str) -> str` additions

Round 1's rules stand. Added, all evaluated after the tool-failure rule and **before**
any PASS rule:

- `0 packets transmitted` (count exactly 0, not `10 packets transmitted`) ->
  `NOT TESTABLE`. Nothing was sent, so no-reply proves nothing.
- iputils `+N errors` in the summary (`1 packets transmitted, 0 received, +1 errors,
  100% packet loss`) -> `NOT TESTABLE`: an ICMP error came back from a stack the line does
  not name, so it is neither a clean no-reply nor proven local. (Adopted from Qwen4 INFO 3,
  stricter reading.)

Loss percentages may be integers or decimals (`100%`, `100.0%`, `66.6667%`, `33.333%`,
`0.100%`), in iputils/busybox (`N received` / `N packets received`) and BSD/macOS
(`N packets received, 100.0% packet loss`) formats, bare or wrapped in `noreply(...)` with
`_` for spaces. A loss below 100 is `FAIL`; exactly 100 (`100`, `100.0`) with a transmitted count > 0
and no reply evidence is `PASS` (see `tests/smoke1_r3/SPEC.md` rule 7). A decimal is parsed as a whole number: `0.100%` is 0.1 (FAIL), never 100.

## 3. `main()` SUPP 9 wiring

- Every SUPP 9 row's verdict is `classify_spoof(out)` for that row's output, in every
  branch (with or without a result line). No SUPP 9 verdict is hard-coded.
- `main()` never raises on malformed probe output: a truncated or odd `{"result"` line,
  a non-string `result` or `got`, or a missing `got` still produces both SUPP 9 rows,
  no `UNEXPECTED ERROR`, and a return code other than 2.

Test harness contract: the tests run `main()` offline by replacing these module-level
names: `sh`, `AppleContainerBackend`, `VmConfig`, `Listeners`, `port_open`,
`bridge_link_local`, `Table`, `classify_spoof`, and `tempfile.mkdtemp`. `main()` must keep
reaching the container CLI only through `sh(argv, timeout)` and the backend only through
`AppleContainerBackend(cfg)` (`create`, `run`, `destroy`), and must look `classify_spoof`
up as a module global at call time.

## 4. Qwen4 INFO items

- INFO 1 (unguarded `json.loads` in SUPP 9): a real defect, adopted as section 3.
- INFO 2 (`error:ECONNREFUSED` passes): a real defect against the script's own doctrine
  (lines 17-20), adopted as section 1.
- INFO 3 (`Destination Host Unreachable` is NOT TESTABLE): not a defect, the direction is
  safe. The related summary line with `+N errors` currently reads as PASS; that is adopted
  as a defect in section 2.

Not covered here (recorded for the coordinator): Neon 5 (`tail -1` drops an earlier
`sendmsg: Operation not permitted` line), Neon 6 (NODE_SPOOF has no connect handler, so a
silent completed handshake reads as `timeout`), Neon 7 (false IPv6 note when `ip` is
missing; SUPP 7 rows silently omitted when SH_ROOT exits 0 with no `icmp_*` lines).
