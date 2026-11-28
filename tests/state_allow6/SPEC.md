# state_allow6 acceptance spec

- SF1 (N1): the allowlist match is exact-case. Write to `.subagent/RESULT.json`, `.subagent/Result.json`, `.subagent/TEST_CHANGE_REQUEST.md`, a reviewer's `.subagent/REVIEW/result.json`, and a look-alike name (`teﬆ_change_request.md`, U+FB06) is DENY on every filesystem.
- SF2 (N2): a Write to `//<ws>/.subagent/session.json`, `//<ws>/.subagent/result.json/x` and a `//`-prefixed protected test file is DENY. A `//`-prefixed report file is treated the same as its plain form (consistency).
