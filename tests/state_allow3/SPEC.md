# state_allow3 acceptance spec

- SC1: Write to `.subagent/link/../result.json` (link = symlink to a directory outside the workspace) and `.subagent/./result.json` through a symlinked intermediate are DENY.
- SC2: any `..` component in a report-file path is DENY.
- SC3: plain bash redirects into the report files are never ALLOW (regression after round 2).
