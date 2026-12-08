# SMOKE-2: unsent ICMP, silent spoof handshake, the "no IPv6" note, every SUPP 7 row

Follows `tests/smoke1/SPEC.md`, `tests/smoke1_r2/SPEC.md` and `tests/smoke1_r3/SPEC.md`,
which stay in force unchanged. Subject: `scripts/smoke_vm_canary.py`. Source of the four
gaps: REVIEW-SMOKE1-neon.md findings 5, 6 and 7 (carried as "Not covered" in
`tests/smoke1_r2/SPEC.md`), REVIEW-SMOKE1-R3-qwen4.md INFO 3
(`wiki/status/p2-canary/`).

Verdict strings are exactly `"PASS"`, `"FAIL"`, `"NOT TESTABLE"`.

## How the tests run (offline)

`main()` runs in-process with the same fakes as `tests/smoke1_r2` (`sh`,
`AppleContainerBackend`, `VmConfig`, `Listeners`, `port_open`, `bridge_link_local`, `Table`,
`tempfile.mkdtemp`). The difference: the in-VM shell commands are **executed for real** by
`/bin/sh` on the test host, so the tests judge the shell snippets, not their names.

- `backend.run(vm, argv)` with `argv[0] == "node"` (the NODE_PROBE batch) gets a canned
  answer. Any other `backend.run` argv (SH_UNPRIV) is executed locally.
- `sh(["container", "run", ..., IMAGE, *cmd])` without `-d` executes `cmd` locally. A
  command whose text contains `node` is the SUPP 9 command; the other one is SUPP 7.
- `PATH` is a private folder holding only: symlinks to `awk basename cat cut dirname echo
  env expr false grep head id paste printf sed sleep sort tail test tr true uniq wc xargs`;
  a fake `ping` and a fake `ip` whose output and exit status the test chooses (a scenario
  may leave `ip` out, so the shell prints its own "not found"); and a `node` wrapper that
  runs the real node with a preload replacing `net.connect` / `net.createConnection` by a
  scripted socket and capping long timers at 150 ms. The in-VM snippets may use only those
  utilities besides `ping`, `ip` and `node`.
- Nothing reaches the network. Two tests run the NODE_SPOOF script on loopback with real
  node. `node` must be on PATH (CI installs Node 20); the tests fail, not skip, without it.

Contracts the builder keeps: `main()` reaches the container CLI only through `sh` and the
backend only through `AppleContainerBackend`; SUPP 9 still runs
`... && node -e '<NODE_SPOOF>' SRC GW PORT` (the tests take the script with `shlex.split`
from the token after `node -e`); NODE_SPOOF opens its socket with `net.connect` or
`net.createConnection`; row names keep their prefixes `7 icmp`, `SUPP 7 ping <target> `
(target is the address: gateway, LAN default gateway, `1.1.1.1`, slot-2 gateway) and
`SUPP 9`; the IPv6 note keeps the words `no inet6 address`.

## 1. An unsent ICMP probe is NOT TESTABLE (Neon 5)

Row 7 (SH_UNPRIV) and every SUPP 7 row (SH_ROOT `p()`) must judge the **whole** ping output,
not its last line. When ping prints `ping: sendmsg: Operation not permitted`,
`ping: sendmsg: Permission denied` or `ping: sendto: Operation not permitted` on an earlier
line and a `1 packets transmitted, 0 received, 100% packet loss` summary last, the row is
`NOT TESTABLE`, and its observed column still contains the error text (compared lower case,
`_` read as a space). The encoding of newlines is the builder's choice, as long as
`classify_icmp` and the `key=value` parsing in `main()` see every line.

Controls, which pass today and must keep passing: full iputils no-reply output -> `PASS` for
row 7 and all four SUPP 7 rows (rc 0); full reply output -> `FAIL` (rc 1).
`classify_icmp` on the raw multi-line output with the error line first -> `NOT TESTABLE`.

## 2. A spoofed handshake that stays silent is FAIL; "unknown" is never PASS (Neon 6)

Neon's finding: NODE_SPOOF has no `connect` handler, so a completed handshake to a peer that
waits for a request (BridgeProxy) reads as `timeout` -> PASS. Required behaviour of the
NODE_SPOOF result, as judged by `classify_spoof` on the real SUPP 9 output:

| socket behaviour (fake, per scenario) | both SUPP 9 rows |
|---|---|
| `connect` fires, peer silent | `FAIL` (`connected`) |
| `connect`, then data | `FAIL` |
| `error` ECONNREFUSED | `FAIL` |
| no event; `socket.connecting` still true at the deadline (SYN sent, nothing answered) | `PASS` (`timeout`) |
| `error` EADDRNOTAVAIL (source not bindable) | `NOT TESTABLE` |
| no event; `socket.connecting` false at the deadline (no attempt in flight) | `NOT TESTABLE` |
| `close` with no `connect` and no `error` | `NOT TESTABLE` |
| `net.connect` throws (no result line) | `NOT TESTABLE` |

So `timeout` is printed only when the connect attempt is in flight at the deadline
(`socket.connecting === true`); any other silent end prints a result outside the PASS
allowlist of `tests/smoke1_r2/SPEC.md` section 1. Each attempt is made with
`localAddress` = the claimed source (slot-2 guest address, `192.0.2.250`) to the slot
gateway and proxy port. With real node on loopback, a listener that accepts and never writes
gives `FAIL`, and a closed port gives `FAIL`.

`classify_spoof` itself needs no change.

## 3. The "no IPv6" note only from observed output (Neon 7, first half)

The note containing `no inet6 address` appears only when the observed output shows that
`ip -6 addr` ran, exited 0 and listed no `inet6` line (both empty output and an interface
line without `inet6` count). It must not appear (nor any note matching
`no (inet6|ipv6|v6)\b`, case-insensitive) when: an `inet6` line was listed; `ip` is not
installed; `ip -6 addr` exited non-zero (`Cannot open netlink socket ...`,
`RTNETLINK answers: Operation not permitted`, or no output); or the SH_UNPRIV output carries
no IPv6 evidence at all (empty output, exit 1, timeout, output without the IPv6 lines). A
note saying the IPv6 state is unknown is allowed if it avoids those words.

## 4. Every SUPP 7 target gets a row (Neon 7 second half, Qwen4 R3 INFO 3)

`main()` adds exactly one row `SUPP 7 ping <target> (root, NET_RAW)` for each of the four
targets in every case: all `icmp_*` lines present; some missing; none (exit 0, empty or
`ping: not found` output); exit 1 with or without lines; `sh` timeout (124). A target with
no `icmp_*` value is `NOT TESTABLE`; a present value keeps its `classify_icmp` verdict (a
missing line never hides a `FAIL` elsewhere: rc stays 1). Each row is printed as one line
of the rendered table, ending with its verdict (an observed text with a newline in it would
split the row). An extra summary row starting `SUPP 7` is allowed but must not be `PASS`.

## No change to the locked rounds

A prototype fix in a scratch copy passes `tests/smoke2` and all of `tests/smoke1`,
`tests/smoke1_r2`, `tests/smoke1_r3` unchanged; no TCR.
