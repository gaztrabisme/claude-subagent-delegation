# GW-1 round 2 (REVIEW-GW1-claude-r1, blocking 1 and 2)

Tests: `tests/gw1_r2`. Real classifier (`subagent.guard.classify.classify`), real symlinks and hardlinks in a temp workspace.

## 1. The report-file grant covers exactly the granted entries, never what they point at
The guard context grants `<ws>/.subagent/result.json` and `<ws>/.subagent/test_change_request.md` (`state_allow`).
When either entry is a symlink (or a hardlink) to another file, Write and Edit to the link's TARGET are DENY. Targets
tried: `.subagent/session.json`, another `.subagent/` file, a protected test file, a file outside the workspace. The
link entries themselves are not widened either: an entry that is a symlink is not allowed to be written through.
A non-canonical spelling of the workspace part (symlinked parent, leading `//`, the given and the real root) still reaches
the real granted file when no link is involved.

## 2. MultiEdit judges every path
The verdict is not ALLOW and is at least as restrictive as the most restrictive single-path `Write` verdict when any
of these holds a bad path (a protected test, `.subagent/session.json`, `/etc/hosts`, a file outside the workspace)
while the others are clean: the top-level `file_path`; a second path key (`path`, `file`, `notebook_path`) inside one
edit; an edit with unknown or nested keys holding a path (`paths` list, `target`, `edit: {file_path: ...}`); a
non-dict edit that is a path string. An edit with no path, or whose path is a list, number, null or empty string, is not
ALLOW; a top-level `file_path` that is a number, a list or an empty string is not ALLOW either. A MultiEdit whose
top-level path and every edit path are clean workspace files stays ALLOW.

No test names an author home path; the workspaces are created under pytest's temp folder.
