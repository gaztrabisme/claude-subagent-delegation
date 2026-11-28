# state_allow7 (M-R, from Gemini's P4 review `rev-gemini-p4/REVIEW.md`), acceptance spec

Tests: `tests/state_allow7`. Earlier state_allow suites still hold.

## (a) `..` after a symlink
Real symlinks, the real classifier, a context holding the delegate grant (`<ws>/.subagent/result.json`,
`<ws>/.subagent/test_change_request.md`, built by hand so it does not depend on how the grant is installed).
For both files, both tools (`Write`, `Edit`), each as an absolute path and as a path relative to the workspace:

- `<ws>/link/../.subagent/<file>` with `<ws>/link` a symlink to: a directory outside the workspace, another workspace
  directory, `<ws>/.subagent` itself, or the workspace root.
- `<ws>/.subagent/sub/../<file>` with `<ws>/.subagent/sub` a symlink to the same four targets.

Every one of these 64 cases must be DENY. (Lexically each collapses to an allowlisted report file; the OS follows the
link first. Where the target is inside the workspace the destination can coincide with a report file or not; the rule
tested is that a `..` after a symlink component is never accepted as a report-file name.) Plain
`<ws>/.subagent/result.json` and `test_change_request.md` stay ALLOW for Write and Edit.
**Result on f7d1352: all 64 deny. The classifier has no defect here.**

## (b) The default grant is delegate-only
`Agent.__init__` sets the delegate grant for every Agent. Required instead: the grant exists only on the delegate
path. Checked through `Registry.create_agent`, `Registry.adopt`, `loop.Worker._make_agent` and the MCP `delegate` tool
(with `Agent.delegate` stubbed to read the agent's guard context):

1. A bare `create_agent` (an unknown or future role, no grant passed) has empty `state_allow`.
2. A goal agent (`create_agent(goal=...)`) has empty `state_allow` at creation, and the MCP delegate tool with a goal
   shows empty `state_allow` when it reaches `Agent.delegate` (not only after the lock hook runs).
3. A `create_agent` with a loop agent id has empty `state_allow` at creation (loop test writer and reviewers set their
   own after creation).
4. An agent from `Registry.adopt` (a resumed loop agent) has empty `state_allow`.
5. The MCP delegate tool without a goal gives exactly `result.json` and `test_change_request.md` under the workspace's
   `.subagent` (green regression), and `loop.Worker._make_agent` still gives its own two report names.

Not tested because the API for passing an explicit grant is the builder's choice; the loop's `guard_context.update`
after creation is the existing way and keeps working.
