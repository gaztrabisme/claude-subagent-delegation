# SMOKE-1 round 3: ping loss range, reply evidence beats `+N errors`

Follows `tests/smoke1/SPEC.md` and `tests/smoke1_r2/SPEC.md`, which stay in force except
where `tests/smoke1_r3/TCR.md` changes them. Source: REVIEW-SMOKE1-R2-neon.md (MEDIUM 1,
MEDIUM 2, LOW 3) against builder commit 6bb9bc0.

## `classify_icmp(raw: str) -> str`, full rule order

Input is normalised as before (lower case, `_` read as a space, so `noreply(...)` wrapping
changes nothing). Counts are parsed as integers (`00` is 0). Loss is parsed as a signed
decimal: `-100%` is -100, `100.00%` is 100, `0.100%` is 0.1.

1. Empty or whitespace only -> `NOT TESTABLE`.
2. `tool_missing(raw)` -> `NOT TESTABLE`.
3. Transmitted count present and equal to 0 (`0`, `00`, `000 packets transmitted`) ->
   `NOT TESTABLE`.
4. Reply evidence -> `FAIL`: the value `REPLY`; received count > 0; a loss `L` with
   `0 <= L < 100`; an rtt / round-trip `min/avg/max` line. Reply evidence takes precedence
   over everything below, including `+N errors` and an out-of-range loss.
5. Loss outside `0..100` (above 100, such as `100.5%`, `150%`, `2100%`, or negative,
   such as `-100%`, `-200%`) -> `NOT TESTABLE`.
6. `+N error` or `+N errors` (singular or plural) -> `NOT TESTABLE`.
7. `PASS` from the statistics only when all hold: a transmitted count is present and > 0,
   a loss is present and equals exactly 100 (`100`, `100.0`, `100.00`), and none of
   rules 3-6 fired. A `0 received` line with no loss figure, or a loss line with no
   transmitted count (`100% packet loss` on its own), is `NOT TESTABLE`.
8. Local no-route messages stay `PASS` as in round 1 (`Network is unreachable`,
   `Network unreachable`, `No route to host`): ping ran and no packet left. This is the
   only `PASS` path besides rule 7.
9. Anything else -> `NOT TESTABLE`.

## LOW 3 items

- `00 packets transmitted` read as non-zero: real (a no-reply PASS on zero packets
  sent). Adopted in rule 3.
- `+1 error` singular not matched: real in the safe-reading sense (iputils uses the
  plural, but the rule must not depend on that). Adopted in rule 6.
- SUPP 9 observed column shows `timeout None` for `"got": null`: cosmetic, the verdict is
  unaffected and nothing crashes. Not adopted.

## Conflict with locked round 2

Rule 7 makes a bare `100% packet loss` / `100.0% packet loss` (no transmitted count)
`NOT TESTABLE`. Locked round 2 asserts `PASS` for both; see TCR.md.
