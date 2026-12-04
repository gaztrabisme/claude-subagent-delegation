# GW-1 round 4 (REVIEW-GW1-claude-r3 blocking, REVIEW-GW1-neon-r3 findings 1 and 2)

Tests: `tests/gw1_r4`. Real classifier on real files, real symlinks.

## 1. A workspace spelled with `..` after a symlink is judged at its real location
Two shapes, both built under pytest's temp folder: `<b>/sym/..` where `sym -> <b>/other/inner` (the real workspace is
`<b>/other`, the lexical collapse is `<b>`), and `<b>/a/../ws` where `a -> <b>/other_dir/sub` (the real workspace is
`<b>/other_dir/ws`, the lexical collapse is `<b>/ws`, an unrelated directory). With that spelling as `workspace`:
- Write to `<real>/.subagent/x.json`, absolute and relative, is DENY;
- Write to a protected test (the context names its real path) is DENY as Write, as MultiEdit and as a Bash redirect,
  absolute and relative;
- Write to a file at the lexical-collapse location (outside the real workspace) is not ALLOW, and neither is a Bash
  redirect to it;
- a clean `<real>/src/ok.py` stays ALLOW.
The relative-workspace rules of tests/gw1_r3 still hold.

## 2. MultiEdit values that are not scalars
An edit whose `old_string`, `new_string` or `replace_all` is a dict, a list or a nested structure (empty or not) makes the
MultiEdit not ALLOW. When such a structure holds a bad path (a protected test, `/etc/passwd`, `.subagent/session.json`) the
verdict is at least as restrictive as a single Write to it. Unchanged: a string `old_string`/`new_string` that merely looks
like a path (`tests/test_locked.py`) and a boolean `replace_all` in an otherwise clean MultiEdit stay ALLOW.

No test names an author home path.
