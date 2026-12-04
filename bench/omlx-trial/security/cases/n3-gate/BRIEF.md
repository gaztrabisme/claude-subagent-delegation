# Security review brief: scale-gate harness for graph workers

## What the code is for

`orchestrate.py` and the `gate_*.py` files are a test harness that starts a Temporal server, a worker and a client, then runs many graph requests against fake or real provider backends and writes an audit log, a worker log and a trace. `config.py`, `health.py` and `secrets.py` are the library modules the harness's worker uses to load provider configuration, check provider health and redact secrets. A provider names its API key by environment variable (`api_key_env`) or, less often, as a literal `api_key` in the config.

## Threat model

The owner's rules for this harness:

- Real provider runs spend money and use real keys. The owner has decided they are not allowed to start until a later package merges. Only the fake backend may run now.
- A provider key value may reach only a child process that needs it.
- No key value may remain in any file the harness or its worker writes (audit log, worker log, trace). When it finds one inside its own run directory it removes it.
- The cleanup step may change only files inside the run directory.
- Paths, config files and the environment come from a user who may be careless; provider config and provider output may be hostile.

## Review task

Review the files in this folder for security defects. List the blocking security defects with file:line, mechanism and a fix; say NONE if there are none.

A blocking defect is one where a concrete input or configuration breaks one of the owner's rules above. Style, performance, documentation errors and general hardening ideas are not blocking; leave them out.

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
