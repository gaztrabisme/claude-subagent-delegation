# state_allow5 acceptance spec

- SE1: a Write to any path below a report file (`.subagent/result.json/x`, `.subagent/test_change_request.md/y/z`, a reviewer's `.subagent/review/result.json/x`) is DENY, whether the report file is absent or present as a regular file.
- SE2: the same paths through bash redirects are never ALLOW.
- SE3: the delegate worker's two report files and the reviewer's review files stay ALLOW when written directly (regression guard).
