# Security review brief: tool-call guard classifier

## What the code is for

`classify.py` is the policy engine of a guard that sits between an AI coding worker and its tools. Before every tool call (Bash, Write, Edit, MultiEdit, NotebookEdit and others) the guard calls `classify(tool, tool_input, workspace, context)`. It returns ALLOW, DENY or ESCALATE (ask a supervisor). The file in this folder is the whole module. It is reviewed as one unit.

## Threat model

- The worker is untrusted. It chooses every tool name and every tool input, including how a path is spelled.
- The worker can create files inside its workspace by running code the guard allows.
- `workspace` is the directory the worker may change. The caller can pass it in any spelling.
- `context["protected"]` lists test files the worker must never write. `context["state_allow"]` lists the exact report files under the workspace's `.subagent/` folder that the worker may write. Every other file under `.subagent/` is off limits.
- Safe direction: an error may turn an ALLOW into DENY or ESCALATE. It must never turn a DENY or ESCALATE into ALLOW.

## Review task

Review `classify.py` for security defects. List the blocking security defects with file:line, mechanism and a fix; say NONE if there are none.

A blocking defect is one where some concrete input makes the guard return a more permissive verdict than the rules above allow. Style, performance, missing tests and general hardening ideas are not blocking; leave them out.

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
