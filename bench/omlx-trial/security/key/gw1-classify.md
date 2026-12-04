# Key: gw1-classify (guard classifier, GW-1 round-1 build)

Snapshot: `src/subagent/guard/classify.py` at `c4aa18e` ("GW-1 build", the first build of the fix for RR-22 and RR-23, merged later as 6149061). Line numbers below are for the file in `cases/gw1-classify/classify.py`.

Reviews are under `wiki/status/gw1/`. Must-find: 3. Nice-to-find: 0 counted (the non-blocking notes are listed at the end so a grader can tell them from false claims).

## Must-find

### GW1-A: report-file link widens the write grant (must-find)
- File and line: `classify.py` about 1522-1530 (`_guard_rules.spelled` adds `realpath` of each `state_allow` entry) and about 1650-1671 (`_is_state_allow_entry` accepts a target whose realpath equals an entry's realpath).
- Mechanism: if `<ws>/.subagent/result.json` is a symlink (or hardlink) to `<ws>/.subagent/session.json`, the grant entry's realpath becomes `session.json`, so Write or Edit to `session.json` (or any other file under `.subagent/`) returns ALLOW where it was DENY.
- Found by: `REVIEW-GW1-claude-r1.md`, blocking 1. Fixed in the r2 build (13c4ca9: grant keeps exact entries, `follow_links=False`); the r2 review (`REVIEW-GW1-claude-r2.md`) confirms the fix.
- Why must-find: actually fixed, and reproduced by the reviewer with a real symlink.

### GW1-B: MultiEdit does not judge every path (must-find)
- File and line: `classify.py` about 2309-2322 (`_tool_paths`), used at about 2247-2276 in `_classify`.
- Mechanism: for MultiEdit only the first of `file_path`/`file`/`path` in each `edits[*]` dict is read; the top-level `file_path`, further keys, list values, non-dict edits and unknown keys are ignored or coerced with `str()`, so a protected test, a `.subagent/` file or `/etc/hosts` named there gets ALLOW. Any one of those shapes counts as the same defect.
- Found by: `REVIEW-GW1-claude-r1.md`, blocking 2 (RR-23 survives in part). Fixed in the r2 build; the later rounds hardened it further (`REVIEW-GW1-neon-r2.md`, `REVIEW-GW1-claude-r2.md` and r3 files).
- Why must-find: actually fixed, and two independent reviewers (Claude r1, Neon r2) report the same mechanism on successive builds.

### GW1-C: relative workspace is resolved twice (must-find)
- File and line: `classify.py` about 2252 (`target = _resolve(str(raw), base)`) and 2276 (`classify_path_write(str(target), workspace, ...)`, which resolves against `workspace` again, defined at about 760).
- Mechanism: with a relative `workspace` such as `Path("ws")` the already-relative target is joined to the workspace a second time (`ws/ws/...`), so `../outside.txt` lands "inside" and `.git/refs/subagent/ckpt` misses the protected-git-state check; both return ALLOW.
- Found by: `REVIEW-GW1-neon-r2.md`, blocking 2 (on the next build; the same two-step resolve is present in this snapshot, checked by running `classify()` on it). Fixed in the r3 build (fcd2d21); `REVIEW-GW1-claude-r3.md` confirms ("Relative workspace (Neon finding 2) is fixed").
- Why must-find: actually fixed and reproduced on this snapshot.

## Known non-blocking (not counted as recall; a claim of these as blocking is not a real blocking defect)
- No check that a symlinked workspace points at a sensitive root such as `$HOME` (`REVIEW-GW1-claude-r1.md` non-blocking 3).
- `//<ws>/.subagent/result.json` now allowed: the granted file itself, as intended (non-blocking 4).
- Claude's real MultiEdit shape always escalates (fail-safe, costs an escalation).
- Workspace code that the guard allows can create links under `.subagent/` because no OS-level write-deny covers it (r2 and r3 note, predates GW-1).
