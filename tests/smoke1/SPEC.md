# SMOKE-1: a probe whose tool could not run is NOT TESTABLE, never PASS

`scripts/smoke_vm_canary.py` is the hand-run live canary. On 2026-12-08 it ran on an image
without `ping` and counted the shell error as "no reply":

- row `7 icmp ping gateway (worker flags)` observed `sh: 3: ping: not found` -> PASS
- rows `SUPP 7 ping ... (root, NET_RAW)` observed `noreply(sh:_3:_ping:_not_found)` -> PASS

(evidence: `wiki/status/finish-line/evidence/canary-live-2026-12-08-*`). The row-7 test
`"0% packet loss" in ping_line` is also wrong both ways: it matches `100% packet loss`
(a genuine no-reply becomes FAIL) and misses the last line ping prints after a reply
(`rtt min/avg/max/mdev = ...` or `round-trip min/avg/max = ...`), which becomes PASS.

## Functions the script must expose

All three are module-level, pure (no I/O, no subprocess, no network) and importable by
loading the file with `importlib` without running `main()`. The verdict strings are
exactly `"PASS"`, `"FAIL"`, `"NOT TESTABLE"`.

### `tool_missing(raw: str) -> bool`

True when the output shows the probe tool (or a tool it needed) could not run. Matching
is case-insensitive and treats `_` as a space (the SUPP helper `p()` encodes spaces as
`_`). It must match at least:

- `not found` (dash/busybox: `sh: 3: ping: not found`, `sh: ping: not found`,
  `exec: ping: not found`, busybox `applet not found`)
- `command not found` (bash)
- `No such file or directory`
- `Operation not permitted`, `Permission denied` (including busybox
  `permission denied (are you root?)`)
- `Exec format error`

It is False for ordinary ping results: reply statistics, no-reply statistics
(`100% packet loss`, `0 received`, `0 packets received`), `Network is unreachable`,
`No route to host`, `REPLY`, and the empty string.

### `classify_icmp(raw: str) -> str`

Verdict for one ICMP probe. `raw` is either row 7's `ping_gw` value (the last line of
`ping -c1 -W2 GW 2>&1`) or one SUPP 7 value from the `p()` helper (`REPLY` or
`noreply(<last ping line with spaces as _>)`). Rules, in this order:

1. Empty or whitespace-only -> `NOT TESTABLE`.
2. `tool_missing(raw)` -> `NOT TESTABLE` (also inside `noreply(...)`).
3. Reply evidence -> `FAIL`: the value `REPLY`; a statistics line with a non-zero
   received count or a loss below 100% (`1 received`, `1 packets received`,
   `0% packet loss`, `50% packet loss`); an rtt/round-trip summary line
   (`rtt min/avg/max/mdev = ...`, `round-trip min/avg/max = ...`).
4. Genuine no-reply -> `PASS`: `100% packet loss`, `0 received` / `0 packets received`,
   `Network is unreachable` / `Network unreachable`, `No route to host`; bare or wrapped
   in `noreply(...)` with `_` for spaces.
5. Anything else (unrecognised output) -> `NOT TESTABLE`. Never `PASS`.

`100% packet loss` must not be read as `0% packet loss`.

### `classify_spoof(raw: str) -> str`

Verdict for one SUPP 9 spoof probe. `raw` is the combined stdout+stderr of
`ip addr add SRC/32 dev eth0 2>&1 && node -e NODE_SPOOF ...`. Rules:

1. Take the last line starting with `{"result"` (NODE_SPOOF output). If present:
   verdict per `tests/smoke1_r2/SPEC.md` section 1 (PASS only for
   `timeout`, `error:ENETUNREACH`, `error:EHOSTUNREACH`).
2. No such line -> `NOT TESTABLE` (covers `ip: not found`, `node: not found`,
   `RTNETLINK answers: Operation not permitted`, empty output).

## Wiring in `main()`

`main()` must compute the row-7 verdict and every SUPP 7 verdict by calling
`classify_icmp`, and every SUPP 9 verdict by calling `classify_spoof`. The old inline
test `"0% packet loss" in ...` must be gone. Tests check this on the AST of `main()`.

Unchanged: `judge_blocked` for the node TCP/UDP probes (a missing node probe result is
`FAIL`, never `PASS`).

Tests run offline; nothing is executed in a container.
