# GW-1 (RR-22 and RR-23), acceptance spec

Tests: `tests/gw1` (115 cases). Real classifier, real `Registry`, `Agent` and `InProcessServer`, real symlinks.
The temporalio extra must be installed for the graph-activity cases (`uv sync --extra graph`); without it they skip.

## RR-22: a non-canonical workspace keeps every rule
Five ways to spell the same workspace: through a symlinked parent, with a trailing slash, with `.` and `..`
components, with a leading `//`, and (macOS) under `/tmp`, which is a symlink to `/private/tmp`.
Five ways to create the agent: bare `Registry.create_agent`; `graph/activities._dispatch_blocking`;
`graph/registry_dispatcher.RegistryDispatcher.run`; the MCP `delegate` tool; `InProcessServer.delegate`
(the runs are stubbed after the agent exists, so the agent's own workspace and guard context are what is judged).

1. `Write`, `Edit`, `MultiEdit` and a Bash redirect to `.subagent/x.json`, and to a protected test file, are DENY for
   every spelling of the target: through the given root, the real root, and each with a leading `//`. The protected
   entry in the guard context is tried in both the given and the real spelling.
2. For the goal-less delegate paths (MCP delegate, InProcessServer) the grant allows `result.json` and
   `test_change_request.md` (Write and Edit) through the given and the real root, and allows nothing else under
   `.subagent/` (`x.json`, `notes.md`, anything below a report file). A given spelling that contains `..` is refused by
   design (state_allow7), so for it only the real spelling must be allowed.
   These need the state_allow round 7 grant (`Agent.grant_report_files`); on a tree without it they fail for that reason too.

## RR-23: MultiEdit judges every path
`MultiEdit` with one clean workspace file and one bad path, the bad one first, second and last of three, in three
shapes (a plain `edits` list, the omp hook's `ast_edit paths[]`, the omp hook's `lsp rename_file` `[file, destination]`).
Bad paths: outside the workspace, `<ws>/.git/config`, a protected test file, `<ws>/link/x` through a symlink to an outside
directory, `/etc/hosts`, `~/.zshrc`. The verdict is not ALLOW and is at least as restrictive as the most restrictive
single-path `Write` verdict. A MultiEdit of only clean workspace paths stays ALLOW.

## Results
Fuse head (8e445e4): 64 failed, 51 passed. A scratch prototype on the state_allow r7 tree (resolve the workspace in
`Agent`, collapse `//`, compare against the real root, judge every MultiEdit path, canonicalise the target prefix for
the grant) passes all 115.
