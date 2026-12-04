# GW-1 round 3 (REVIEW-GW1-neon-r2, REVIEW-GW1-claude-r2 non-blocking)

Tests: `tests/gw1_r3`. Real classifier (`subagent.guard.classify.classify`) on real files in a temp workspace.

## 1. Path lists are judged whole
A path list (top level or inside an edit; `paths`, `file_paths`) that holds a nested list, a dict, a non-string, an
empty value or is itself empty makes a MultiEdit not ALLOW. A bad path (a protected test, `/etc/hosts`) nested anywhere in
such a structure gives a verdict at least as restrictive as a single `Write` to that path.

## 2. Unknown keys are not trusted
MultiEdit keys outside the known set are not ALLOW. Known top-level keys: `file_path`, `edits`. Known per-edit keys:
`file_path`, `path`, `file`, `notebook_path`, `old_string`, `new_string`, `replace_all`. Tested unknown keys: `files`,
`filenames`, `targets`, `destinations`, `file_name`, `to`, `uri`, `src`, `dst`, `location`, `output`, each holding a
protected test or `/etc/hosts`, at the top level and inside an edit. The all-clean shapes of tests/gw1 and tests/gw1_r2
stay ALLOW.

## 3. A relative workspace is resolved once
With `workspace=Path("ws")` and the process working directory at its parent (`cwd=None`): Write `../outside.txt` is not
ALLOW (also as MultiEdit), Write `.git/refs/subagent/ckpt` is DENY, a protected test given relatively is DENY, and a
clean `src/ok.py` stays ALLOW.

No test names an author home path; workspaces live under pytest's temp folder.
