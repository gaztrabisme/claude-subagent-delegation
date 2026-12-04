# R1e acceptance spec (RR-17, decision S145)

A hook driver (claude, codex, dsh: guard is the PreToolUse hook plus the approval socket) refuses to start
where the server's OS boundary does not apply (any platform but darwin). Without the Seatbelt profile a
same-uid worker with the readable approval key can replace the socket and approve its own calls.

Fixed interfaces:
- RE1: `<driver>.boot(...)` returns an error string (or raises RuntimeError) and `<driver>.spawn(...)` raises
  RuntimeError; each message names RR-17 and the missing OS boundary ("OS boundary", "sandbox" or "macOS").
  Nothing is spawned. sys.platform patched to linux and win32.
- RE2: on darwin they boot with no error and spawn as today (regression guard).
- RE3: `subagent doctor --no-probe --json`: each hook provider row has `available` false and `reason`
  naming RR-17 and the platform; on darwin `available` is not false. The text doctor prints the reason
  (stdout or stderr).
- RE4: install path. `subagent init --yes --from <hook driver> --path P` on linux and win32 either exits
  non-zero printing RR-17 and the platform, or writes a config in which every hook provider table carries
  an `unavailable`-style marker whose text names RR-17 (any string value under the provider table
  containing "RR-17"). It never succeeds silently. `subagent install` only registers the MCP server with a
  harness and starts no driver; it is outside this rule and covered by RE4b as unchanged.
- RE5: antigravity and grok drivers (no hook guard) never produce an RR-17 error.
- RE6: dsh is a hook driver too (`runs.py` `_HOOK_DRIVERS`). Off macOS (linux, win32) its `boot()` returns an
  error and its `spawn()` raises RuntimeError, both naming RR-17 and the OS boundary; nothing runs. On darwin its
  `boot()` returns no error.
