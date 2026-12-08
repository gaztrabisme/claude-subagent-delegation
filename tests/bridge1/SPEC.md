# BRIDGE-1: pre-worker bridge reachability check, firewall doctor row, bridge log hygiene

Defect (wiki/status/finish-line/evidence/BRIDGE-1-diagnosis.md): the macOS Application
Firewall blocked incoming connections to the Python interpreter that runs the host bridge
proxy. Every worker connection to `gateway:proxy_port` was accepted and then died
(ENOTCONN on the server's first read, EOF or ECONNRESET on the client). Nothing before the
worker detected it; the worker failed after 215 s with an opaque "Connection dropped".

These tests are locked. They run offline: loopback sockets on 127.0.0.1, the fake
`container` CLI, fake runners. Nothing here touches a real VM, firewall or sudo.

## 1. Pre-worker bridge reachability check

### 1a. The canary gets an HTTP probe: `images/subagent-canary --http HOST:PORT`

- New option `--http HOST:PORT` (same target syntax as `--allow`). It is additional to
  `--allow`, whose meaning is unchanged (IMG-1 and IMG-1b stay valid: a TCP-refused allowed
  path still passes `--allow`).
- With `--http`, the canary opens one TCP connection to the target, sends one HTTP/1.x
  request (request line `METHOD SP target SP HTTP/1.x`) and reads the reply. The probe
  passes only when the reply starts with a real HTTP status line:
  `HTTP/<digit>.<digit> <three digits>` (any status code: 401, 403, 404 and 503 all mean the
  bridge answered).
- The probe fails when the connection is refused, reset or aborted; when the peer closes
  before a full status line arrives (EOF); when it times out (`--timeout`); and when the
  reply is not an HTTP status line (for example an SSH banner or a truncated `HTTP/1.1 2`).
- On failure the canary prints a line `CANARY_BRIDGE_UNREACHABLE <HOST:PORT> ...` (the
  target text exactly as given, then optional detail), prints no `CANARY_OK` and exits
  non-zero. On success its output and exit code are as before (`CANARY_OK`, exit 0).
- The probe request carries no `Authorization`, `X-Api-Key` or `X-Slot-Token` header, and
  never contains a key or token value from the canary's environment. Exactly one connection
  carries request bytes.
- A malformed `--http` value is a usage error (exit 2, `usage error` on stderr), as for
  `--allow`.
- Changing the canary changes the image: the operator rebuilds `subagent-claude:v1` (and any
  other image carrying the canary) and refreshes `vm_images.lock` before a live run.

### 1b. The backend probes the bridge before the worker starts

- `AppleContainerBackend.run()` gates with the live canary (unchanged), and that canary
  command now includes `--http <vm.gateway>:<vm.proxy_port>` exactly once. In `runs.py` the
  bridge proxy is started before `backend.run()`, so this probe reaches the running bridge
  from inside the slot network.
- `check_spawn()` runs before the bridge is started, so its canary carries no `--http`
  (otherwise every run would refuse itself).
- `verify()` still runs no canary. `canary = "off"` keeps its meaning (no in-slot checks);
  these tests do not pin a probe for it.
- When the canary output has a `CANARY_BRIDGE_UNREACHABLE` line and no `CANARY_LEAK` line,
  the gate raises `SpawnRefused` with `reason == "bridge_unreachable"`. A leak still wins:
  any `CANARY_LEAK` line keeps `reason == "canary_failed"` (isolation first).
- `"bridge_unreachable"` is in `subagent.vm.REFUSAL_REASONS`.
- The refusal message (`str(exc)`, which includes `exc.detail`) names the likely cause: it
  contains the word `firewall` (any case), the check `socketfilterfw --getappblocked` and the
  resolved interpreter path `os.path.realpath(sys.executable)` (the firewall rule is per real
  binary path; the bridge runs in this process).
- After the refusal no worker container runs (`subagent-run-*`), no verify container runs, and
  no `container exec` happens. The canary container is removed.
- The gate trace record is written as for any refusal: `op == "gate"`,
  `outcome == "refused"`, `reason == "bridge_unreachable"`.
- Neither the canary argv nor the probe's bytes contain the slot token, a host secret or an
  `-e` environment entry.
- An answering bridge passes and the worker runs.
- Through `runs.py`: a container-lane run whose bridge does not answer ends `FAILED` with
  `bridge_unreachable` in `run.error`, before any worker execution; an answering bridge
  completes and the probe really reached the listener.

### 1c. The real bridge answers the probe without forwarding

The real `BridgeProxy` answers the canary's unauthenticated probe with an HTTP status line
(currently 403), so the canary passes against it, and nothing is forwarded upstream
(`requests_forwarded == 0`, the dummy upstream receives no request).

## 2. Doctor row: the macOS Application Firewall (darwin only)

New module `subagent.firewall`:

- `SOCKETFILTERFW = "/usr/libexec/ApplicationFirewall/socketfilterfw"`.
- `run_socketfilterfw(argv: list[str]) -> tuple[int, str]`: the default runner (exit code,
  stdout text). It raises `OSError` (for example `FileNotFoundError`) when the tool is missing.
- `app_firewall_status(executable: str | None = None, *, runner=None, platform=None) -> dict`.
  `executable` defaults to `sys.executable`; the path checked and reported is always
  `os.path.realpath(executable)`. `platform` defaults to `sys.platform` read at call time.
  `runner=None` means the module attribute `run_socketfilterfw` looked up at call time (tests
  monkeypatch it). The runner is called with an argv whose first element is the socketfilterfw
  path; the only flags the product may use are read-only queries (each `--` argument starts
  with `--get` or is `--listapps`). The product never runs `sudo`, `--unblockapp`, `--add`,
  `--set*` or any other changing flag.
- The returned dict has `state`, `executable`, `warning` and `unblock_command`:

| Situation | `state` | `warning` | `unblock_command` |
|---|---|---|---|
| `platform` is not `darwin` (runner never called) | `not_applicable` | None | None |
| `--getglobalstate` says `Firewall is disabled. (State = 0)` | `off` | None | None |
| enabled (`State = 1`), `--getappblocked <exe>` says `... is blocked.` | `blocked` | text | command |
| enabled, global `State = 2` (block all incoming) | `blocked` | text | command |
| enabled, `--getappblocked <exe>` says `... is permitted.` | `allowed` | None | None |
| runner raises `OSError`, exits non-zero, or prints something unrecognised | `unknown` | any | None |

  When blocked, `unblock_command` is
  `sudo /usr/libexec/ApplicationFirewall/socketfilterfw --unblockapp <realpath>`, for the
  operator to run; the warning contains that command and the real path.
- `subagent doctor --json` has a top-level key `app_firewall` holding that dict for the running
  interpreter. A blocked interpreter is a warning: `ok` and the exit code are as they would be
  without it. In table mode a blocked interpreter prints the warning (with the unblock command)
  to stderr. A missing tool never crashes doctor. On a non-darwin platform doctor never calls
  the runner.

## 3. Bridge log hygiene

- When a client socket raises `OSError` with errno ENOTCONN or ECONNRESET before or while the
  bridge reads the request line, the bridge writes exactly one log record through the
  `logging` module, on a logger named `subagent` or `subagent.*`, at a level no higher than
  WARNING, with no `exc_info`, a one-line message (no newline) that contains the errno name
  (`ENOTCONN` or `ECONNRESET`). No traceback and no socketserver
  "Exception occurred during processing" block reach stderr.
- The per-connection semaphore (`max_connections`) is released: with `max_connections=1`, after
  several such connections a normal request still gets its own answer (403 for an
  unauthenticated request), not 503.
- Test hook: faults are injected by wrapping the accepted socket returned by
  `socketserver.TCPServer.get_request`; the bridge must keep accepting through it (do not
  override `get_request` without calling it).

## Public names the builder adds

- `images/subagent-canary`: option `--http HOST:PORT`; failure line `CANARY_BRIDGE_UNREACHABLE`.
- `subagent.vm`: refusal reason `"bridge_unreachable"` (in `REFUSAL_REASONS`), raised as
  `SpawnRefused` from the gate in `run()`.
- `subagent.firewall`: `SOCKETFILTERFW`, `run_socketfilterfw`, `app_firewall_status`.
- `subagent doctor --json`: top-level key `app_firewall`.
- Bridge log records on a `subagent` / `subagent.*` logger.
