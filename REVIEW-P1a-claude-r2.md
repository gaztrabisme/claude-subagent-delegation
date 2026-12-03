# Security Re-Review (Round 2): P1a staging C1 fix, reviewer: Claude (Sonnet 5.5)

Scope: `git diff 977642d HEAD -- src/subagent/staging.py` at 63246fa (code = 081dcff). Only change: a C1 block in `copy_out` (staging.py:652-678) that (a) refuses written paths whose `NFC+casefold` form collides with another written path or with an unchanged baseline path, and (b) sorts `pending` so deletes run before writes. Probes under /private/tmp/claude-501/p1a-probe-r4/ (APFS case-insensitive, plus a case-sensitive APFS image for Linux-style staged trees).

## Verdict: APPROVE (0 blocking)

C1 is closed. No new way to write, delete or read outside the allowed paths, and no new silent loss. The fix does make an old weakness (delete applied, paired write refused) a little more visible; it is reported, not silent, and needs only permitted deletes, so it is non-blocking (N1).

## C1 closure (probes)

| Probe | Result |
|---|---|
| `foo.py` -> `Foo.py` (APFS) | applied `['foo.py','Foo.py']`, dst = `Foo.py` with content. Closed. |
| `src/` -> `Src/` dir rename | dst keeps `src/x.py` with content (APFS keeps the old dir case). Closed. |
| NFC -> NFD rename | dst keeps one `é.py` with content. Closed. |
| Two case-variant creates (case-sensitive staged tree) | both refused with the collision reason, none applied (see N1 for the paired delete). |
| New `Src/x.py` beside unchanged baseline `src/x.py` | refused (collision). Correct: it would silently overwrite. |
| New `Src/new.py` beside `src/` (different leaf) | applied, no false positive: the fold is on the whole path, so unrelated paths in a case-variant directory are not grouped. |
| Unrelated `a/b.txt` + `A.txt`; new sibling `src/y.py` | applied normally, no collision group. |
| `file -> dir` (`p` becomes `p/q`) | delete first, then create: `p/q` applied. Better than before. |
| Protected names (`CLAUDE.md`, `.git/x`) | still refused. |

## Findings

| ID | Sev | Where | What goes wrong | Repro | Fix |
|---|---|---|---|---|---|
| N1 | non-blocking | staging.py:652-678 and apply loop | Deletes are applied unconditionally first; if the paired write is later refused or fails, the baseline file is gone from `dst` and the worker's version is only in `staged`. Reported (delete in `applied`, create in `refused`), never silent; it needs a delete that `allowed_write_paths` already permits, so a hostile worker gains nothing, but a benign rename loses data. Cases: case rename with `allowed=["src/foo.py"]` (create `src/Foo.py` refused by glob, dst left empty), move to a disallowed dir, delete + two case-variant creates (both refused as collision, dst empty), `dir -> file` (`p/q` deleted, `p` fails "Is a directory"), long-name rename (create fails ENAMETOOLONG from the temp name after the delete). Before the fix the alphabetical order sometimes wrote first; delete-first makes the loss deterministic. | probes `case rename, glob allows only old`, `move to disallowed dir`, `delete + two case variants`, `dir->file`, `long name rename`. | Pair a delete with its fold-equal create (and parent-dir swap); apply the delete only if the write was accepted and succeeded, or write to a temp name, then delete, then rename. |
| N2 | non-blocking | staging.py:654-667 | The unchanged-baseline check applies even on a case-sensitive host. A repo that legitimately holds `foo.py` and `Foo.py` can never have either modified: the change is refused as a collision (fail-closed false positive, reported). | probe `distinct-case baseline pair, modify foo.py`: refused. | Apply the fold rule only when `dst` folds (probe `dst` once with a temp file), or only for groups that touch a created/deleted path. |
| N3 | non-blocking | tests (r4) | The fold rule has no test for the false-positive direction (unrelated sibling in a case-variant directory is not refused, N2 case). Add so later tightening does not over-refuse. | probe `create Src/new.py beside src/`. | Add a passing test. |
| N4 | non-blocking | carry-over | C2 (mode-only, empty dirs), C3 (config-file set), C4-C8, C9-C11 from REVIEW-P1a-claude.md are unchanged by this diff and remain open as non-blocking. | n/a | n/a |

## Re-checked for harm introduced by the diff

- Half-applied `dst` on refusal: the fold refusal is decided before any write, so a collision never leaves partial state beyond N1's delete/write pairing. Failures during the apply loop (OSError) still leave earlier changes applied (pre-existing; reported per path).
- Collision group catching unrelated paths: no. Whole-path fold only; `Src/new.py` beside `src/x.py` and unrelated files pass.
- Escape surface: unchanged. The new code touches only the `pending` list; paths still pass the `.git`/`.subagent`/agent-file/glob filters before it, and all writes and deletes still go through the dir-fd, no-follow helpers.
- `pending.sort` key `(0 if delete else 1, path)` is stable and deterministic.
