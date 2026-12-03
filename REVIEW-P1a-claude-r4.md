# Security Re-Review (Round 4): P1a staging, design "A" (no move-aside), reviewer: Claude (Sonnet 5.5)

Scope: `git diff 7a30d3e 2ffd852 -- src/subagent/staging.py` (tip b542569) and the whole `copy_out` apply path: `_refuse_unsafe_target`, `_rename_fold`, `_stage_write`, the fold/prefix refusal loop, `early` deletes, per-write `rename` then `os.replace`, `committed` flag. Probes: /private/tmp/claude-501/p1a-probe-r5/ (`r.py` re-run, `r2.py`-`r5.py` new), APFS case-insensitive plus a case-sensitive APFS image for `dst`.

## Verdict: APPROVE (0 blocking)

Both round-3 blockers are closed and nothing in the new design destroys data outside the allowed paths. The apply path never removes or moves a directory, never deletes a tree, and the only objects it creates besides the target are its own random `.tmp` files, which it unlinks on every exit path. Remaining items are reporting and usability gaps.

## Round-3 repros

| Repro | Result now |
|---|---|
| R3-1 probe A (dir -> file under `allowed=["src/*"]`) | write refused ("cannot apply change"), deletes refused, `src/pkg/{a,b}.py` intact. Closed. |
| R3-1 probe B (new file named like a `dst` dir holding excluded `.env`, `credentials.json`) | refused, directory and secrets intact. Closed. |
| R3-1 probe C (host-added dir) | refused, intact. Closed. |
| R3-2 probe H (`BaseException` between rename and replace) | no move-aside any more; `dst` keeps one file (`Foo.py` with the old content), no hidden leftovers, nothing lost. Closed. |
| Crash in `_stage_write` (H2) | `dst` unchanged, no leftovers. |

## Findings

| ID | Sev | Where | What goes wrong | Repro | Fix |
|---|---|---|---|---|---|
| R4-1 | non-blocking | write loop, `_rename_fold` then `os.replace` | The rename of the old spelling happens before the replace. If the replace fails (or the process is interrupted) `dst` keeps the old content under the new spelling, but the report says both `Foo.py` and `foo.py` were refused. No data lost; the report and `dst` disagree on the spelling. | probe F: injected ENOSPC on `os.replace`: dst `['Foo.py:orig']`, refused `Foo.py`, `foo.py`. Probe H: same end state after a raise. | After a failed replace, rename back (best effort) or report the new spelling as applied-with-old-content. |
| R4-2 | non-blocking | write loop, `report.applied.append(rel)` | The delete of the paired old spelling is carried out by the rename but never appended to `applied` (only the new path is). `copy_out` therefore under-reports a change it performed. | probes `ok case rename` and E: applied `['Foo.py']` only, `foo.py` gone from `dst`. | Append the old path to `applied` after a committed paired write. |
| R4-3 | non-blocking | refusal loop (dir/file rules) | Legitimate type swaps are always refused now: file -> dir ("write is beneath a file in the baseline"), dir -> file ("write has a pending delete beneath it"). Fail-closed, reported, nothing lost, but a worker that restructures `p` cannot land the change. | probes `file->dir`, `dir->file`, L2, L3: all refused, `dst` unchanged. | Acceptable for v1; document, or support the swap by deleting listed files then `rmdir` an empty directory. |
| R4-4 | non-blocking | `_rename_fold` / `os.replace` | A write (create or paired rename) overwrites a `dst` file that was added by the host after `copy_in` and is not in the baseline (no drift check; same as C9). On a case-sensitive `dst` a rename `foo.py` -> `Foo.py` replaces a host-added `Foo.py`. | probe E4: `dst/Foo.py` = HOSTADDED replaced by "new". | Compare the target hash with the baseline before overwriting; refuse on mismatch. |
| R4-5 | non-blocking | `_rename_fold`, `_refuse_unsafe_target` (check then act) | Host-side races on `dst` (not worker-controlled, outside the S198 bar): if the old spelling becomes a directory after the `lstat`, `os.rename` moves that directory to the new spelling and the write is then refused (dir intact, renamed). If the target becomes a symlink after the check, `os.replace` replaces the symlink entry itself, never following it. No data loss, no escape. | probes T (target becomes dir: refused, host dir intact), T2 (symlink to an outside file: outside file unchanged, `foo.py:new` written), T3 (old becomes dir: dir moved to `Foo.py/`, write refused). | None needed under the bar. |
| R4-6 | non-blocking | `_stage_write` | On SIGKILL or power loss between temp write and replace, `dst` keeps `.<pid>.<hex>.tmp` (the only artifact class left; no backups exist). Parent directories created for the write also remain after a failed write. | by inspection (H2 shows the clean path). | Optional janitor for stale `.tmp` names. |
| R4-7 | non-blocking | carry-over | C2-C11 (mode-only changes, empty dirs, wider config-file set, hard-link leak into `.git`, secret patterns, etc.) are unchanged by this diff. | n/a | n/a |

## New probes

| Probe | Result |
|---|---|
| crash between rename and replace (`os.replace` raising `BaseException`) | `Foo.py:orig`, no leftover; unlinks only its own `.tmp` (R4-1). |
| refused writes leave deletes held: two groups, `B` refused by glob (I); glob allows only the delete (I2) | `A.py` applied; `b.py` kept with "underlying write was refused"; in I2 `s/a.py` kept. |
| TOCTOU on `dst`: target becomes dir (T), symlink (T2), old becomes dir (T3) | no data loss, no escape (R4-5). |
| rename target exists as a different file, case-sensitive `dst` holding `foo.py` and `Foo.py` (E) | worker deletes `foo.py` and edits `Foo.py`: result `Foo.py:upper-new` (consistent, `foo.py` delete unreported, R4-2). Worker only deletes `foo.py`: `Foo.py:upper` kept. Delete both and create `FOO.py` (E3): everything refused ("fold group has more than one delete", collision), both originals kept. |
| host-added `Foo.py` in `dst`, worker renames `foo.py` to `Foo.py` (E4) | overwritten (R4-4). |
| ordinary case rename, 230-byte case rename | applied, content kept. |
| planted `.1.deadbeef.{tmp,old,bak}` in staged | copied as ordinary files, no interference (temp names are `os.urandom(8)`). |
| symlink at `dst/foo.py` (G) | refused, symlink untouched. |

## Other checks

- Names: temp name is `.<pid>.<16 hex>` in the target's own directory, opened `O_EXCL|O_NOFOLLOW`, fd-relative; cannot escape `dst`, cannot collide with a worker-chosen name in practice.
- Roll-back: there is nothing to roll back except the temp unlink; no restore path follows a symlink.
- Ordering between groups: `early` deletes (no paired write, none beneath a write) run first, then writes in sorted order, each with at most one paired old spelling; groups with more than one delete are refused whole; probes I, I2, E3 behave.
- Escape surface unchanged: every path still passes the `.git`/`.subagent`/agent-file/glob/name-length filters, and all mutations go through `dst` dir fds.

## Test change request note (not an edit)

Suggest pinning R4-2 (a committed paired write lists the old spelling in `applied`) in a new locked folder; assertion-only, fail-closed.
