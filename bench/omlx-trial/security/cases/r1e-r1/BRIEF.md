# Security review brief: platform refusal for hook-guarded drivers

## What the code is for

`subagent` runs AI coding workers ("agents") as child processes. Each worker is started by a "driver" for one provider. The drivers `claude`, `codex` and `dsh` rely on a hook that asks a guard before each tool call, and that guard is only a real boundary when the worker runs inside the macOS sandbox profile. On other operating systems these three drivers must refuse to run. The files here are the driver base module, the claude and codex drivers, the registry and agent runtime (`runs.py`) and the settings module (`config.py`). `os_boundary_refusal(driver)` returns the refusal text for a driver that must not run on this OS, or None.

## Threat model

- Off macOS the worker has no sandbox profile. A same-user worker process can read files the tool has written on disk, including secrets kept for the guard.
- Required behaviour: off macOS, a request for one of these drivers is refused with a clear reason, and a refused request leaves no lasting side effects behind.
- The refusal must hold on every route that can start a worker: new request, resume, fallback, and the in-process and graph entry points.
- The platform is read from `sys.platform`. Nothing in the config or the environment may switch the refusal off.

## Review task

Review the files in this folder for security defects. List the blocking security defects with file:line, mechanism and a fix; say NONE if there are none.

A blocking defect is one where a concrete input (on a non-macOS platform) breaks the required behaviour above. Style, performance, message wording and general hardening ideas are not blocking; leave them out.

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
