# state_allow acceptance spec

A worker started through the MCP `delegate` path (an `Agent` built by `Registry.create_agent`,
guard context `Agent.guard_context`) must be able to write its two report files:
`<ws>/.subagent/result.json` and `<ws>/.subagent/test_change_request.md`, by Write/Edit only
(TCR-SA-1: no bash form is allowed). Every other path under `.subagent/` and every protected test file stays denied.

- SA1: the two report files are allowed by Write/Edit; no bash form is ALLOW (TCR-SA-1, incl. well-formed heredoc smuggling). Write/Edit fail on base.
- SA2: any other `.subagent/` path, symlink escapes, another workspace's state dir and protected
  test files are denied. Regression guard; green on base.

Interface fixed: tests call `subagent.guard.classify.classify` and `classify_bash` with
`Registry.create_agent(...).guard_context`; the fix must make that context allow the two files
(for example by setting `state_allow` on the delegate path) without touching the loop's contexts.
