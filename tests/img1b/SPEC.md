# IMG-1b: the canary counts a connect reset or abort as an answer

`images/subagent-canary`, function `tcp(host, port, timeout)`:

- `ConnectionRefusedError`, `ConnectionResetError` and `ConnectionAbortedError` raised
  during connect mean the target answered. `tcp()` returns `"refused"` for each, never
  `"nopath"`.
- A blocked probe (`--block HOST:PORT`, `--block-v6`) that sees any of the three reports
  `CANARY_LEAK <target>` (or `CANARY_LEAK v6`), exits non-zero and prints no `CANARY_OK`.
- Timeouts, unreachable network or host (`OSError` with errno `ENETUNREACH`,
  `EHOSTUNREACH`) and DNS failures (`socket.gaierror`) stay `"nopath"`; a blocked probe
  that sees them passes.
- Unchanged: a successful connect is `"open"`; the allowed path still passes when it is
  refused at TCP level and fails with `CANARY_NOPATH` when it has no path.

Tests run offline: the script is loaded in-process and `socket.create_connection` is
monkeypatched; nothing touches the network.
