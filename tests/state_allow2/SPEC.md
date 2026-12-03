# state_allow2 acceptance spec

Hardening of the delegate path's report-file allowance (guard context from `Registry.create_agent`).

- SB1: a `.subagent` directory that is a symlink out of the workspace makes Write of `.subagent/result.json` DENY.
- SB2: bash that redirects to the report file and anywhere else (`;`, `&&`, second `>`, `tee`, `>>`, newline) is never ALLOW.
- SB3: writes under `refs/subagent/` (git update-ref, Write into `.git/refs/subagent/x`) are DENY.
- SB4: a hardlink named result.json to a file outside the workspace is never ALLOW.
