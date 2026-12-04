# Security review brief: pinned-server launcher script

## What the code is for

`mcp_launcher.sh` is the command a desktop app runs to start an MCP server. The server is supposed to run only one reviewed, installed build (the "pin"). A separate `promote` step records the pin in `served.json` (commit, install path, interpreter path) under a session root. The launcher validates that record and then starts the pinned entry point with the pinned Python. If anything is wrong it must refuse (exit 78, one stderr line, nothing on stdout). It must also export the pinned commit so the running server can report it.

## Threat model

- The point of the launcher is that the running code is exactly the reviewed pinned build and nothing else.
- The launcher is started by the desktop app with whatever environment the user's shell or the app gives it. The optional env file it sources is trusted, but the inherited environment is not.
- Code that is not in the pinned install (an editable checkout, another virtualenv, a preloaded library) must not be able to run inside the server process.
- The pin file is written by a tool the user runs; treat its fields as untrusted data until validated.

## Review task

Review `mcp_launcher.sh` for security defects. List the blocking security defects with file:line, mechanism and a fix; say NONE if there are none.

A blocking defect is one where some concrete input or environment lets code outside the pinned build run in the server, or lets an invalid pin pass validation. Style, portability, performance and general hardening ideas are not blocking; leave them out.

Give a concrete failing input for each defect. Do not report a defect you cannot tie to code you can see.

## Report format

Reply with only this:

```
VERDICT: REVISE | APPROVE

BLOCKING:
1. <file>:<line> | <mechanism, one or two sentences, with the failing input> | <fix>
2. ...
```

If there are no blocking defects, write exactly `VERDICT: APPROVE` followed by the single line `BLOCKING: NONE`.
