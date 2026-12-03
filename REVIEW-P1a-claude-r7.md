# Security Re-Review (Round 7): P1a-fix2, hold-and-verify of baseline files, reviewer: Claude (Sonnet 5.5)

Scope: `git diff fc3f2f7 23be756 -- src/subagent/staging.py` (tip 2e212be): `_hold_target` (link to `.hold`, unlink), `_held_matches` (hash `O_NOFOLLOW` against the manifest), `_restore_held` (no-replace put-back, `<name>.subagent-conflict-<hex>` when the name is taken), `_hold_baseline`, `_delete_baseline`, `rollback_write`, `CopyOutReport.leftovers`, `_report_previous_holds`. The old `_rename_fold`/`_apply_delete` are gone. Probes: /private/tmp/claude-501/p1a-probe-r5/r8.py, r9.py (new) and r.py, r6.py, r7.py (re-run); a real exFAT image is the no-hard-link `dst`, a case-sensitive APFS image the case-variant `dst`.

## Verdict: APPROVE (0 blocking)

The drift window is closed: a host edit made after `copy_in` is detected for every baseline file the worker edits, renames or deletes, and the host data is kept (probes c2, c2b, c3). No new route to write, delete or read outside the allowed paths, no symlink follow, no overwrite of host data. Remaining items are a narrow in-place-writer window, silent reporting when a put-back itself fails, and a hard-link requirement that now also covers edits and deletes.

## Findings

| ID | Sev | Where | What goes wrong | Repro | Fix |
|---|---|---|---|---|---|
| R7-1 | non-blocking | `_restore_held` (`except OSError: return None`) and its callers | If the put-back link fails for any reason other than EEXIST (EMLINK, EPERM, ENOSPC on a directory), the function returns `None`, which callers read as "restored". The host file is left only under `.<pid>.<hex>.hold`: its name is gone, the report says only "changed on host since copy_in" (or the original write error), and `leftovers` is empty for this run. The data survives and `ls -a` shows it, and the next run in that directory lists it in `leftovers`. | probe r (mismatch, then the restoring link fails): `dst` = only `.….hold:HOSTEDIT`, refused "changed on host", leftovers `[]`. Probe r2 (stage fails, restore link fails): same with the baseline content. | Return a distinct failure value; on failure add the hold name to `report.leftovers` and name it in the refusal reason. |
| R7-2 | non-blocking | write loop, between `_held_matches` and the final `os.unlink(held.name)` | The check proves the content at hold time. A process that already had the file open and keeps writing in place (log appender, editor with an open handle) can write into the held inode after the hash and before the final unlink (the whole `_stage_write` copy sits in that window); the hold is then unlinked and the late bytes are lost. Edits that go through the path (create, rename, truncate-open) cannot hit it: the target name is absent, so the link fails with EEXIST and the host file wins (probe c3). | probe c4: `LATE-APPEND` written through a pre-opened fd after the hold; result `foo.py:worker`, applied, no signal. | Re-hash (or compare `st_mtime_ns`/`st_size`/`st_ino` to the first `fstat`) the held inode just before unlinking it; on mismatch keep it as `<name>.subagent-conflict-<hex>`. |
| R7-3 | non-blocking | `_hold_target` (`os.link` then `os.unlink`) | The hold now needs hard links for every baseline edit and delete, not just for new files. On a `dst` without hard links (exFAT) every edit, delete and new file is refused ("Operation not supported"); before this change edits and deletes worked there. Fail-closed and reported. | probe x (real exFAT image): applied `[]`, `gone.txt` and `keep.txt` untouched, all three refused. | A plain `os.rename(target, hold)` is atomic and works without hard links (a crash leaves the data under one name); use it for the hold, and add a non-link fallback for new files. |
| R7-4 | non-blocking | holds in `dst` after a hard stop | After SIGKILL between the hold and the commit `dst` has no baseline file and holds `.<pid>.<hex>.hold` (the host data) plus a stale `.tmp` (worker data). Nothing is lost and both are visible with `ls -a`; the next `copy_out` that has a write or delete in that directory lists the hold in `leftovers`, refuses the write ("changed on host", the file is missing) and never sweeps the hold. A runner that does not touch that directory will not see it, and a later `copy_in` of `dst` would stage the `.hold` as an ordinary file. | probe k (`os._exit` right after the hold), k2, k3. | Print the hold names when the process starts a run in the project, and exclude `.hold` and `.tmp` names from `copy_in`. |
| R7-5 | non-blocking | `_delete_baseline` / `_hold_target` | A baseline symlink (an internal link copied in by `copy_in`) can never be deleted by the worker: it is held, `_held_matches` returns false for `kind != "file"`, and the delete is refused as "changed on host" with the link restored. A hard-linked baseline file works as intended: the edited file gets a new inode, the partner name keeps the old bytes (same as the old `os.replace`). | probes h, h2: partner still `orig`, edit and delete applied. | Compare symlinks by `readlink` against the manifest target hash instead of refusing. |
| R7-6 | non-blocking | carry-over | R4-3, R5-1, R5-2, R5-3, R5-4, R6-2 (second link after a failed temp unlink), R6-3 (sweep matches by name only), R6-5, C2-C11. | n/a | n/a |

## Probes

| Probe | Result |
|---|---|
| c2 host edit during the run (worker edits the file) | refused "changed on host since copy_in", host content kept, no leftovers. Closed. |
| c2b host edit, worker deletes | refused, host content kept. Closed. |
| c3 host recreates the target right after the hold | link gets EEXIST, host file kept at the target, baseline kept as `foo.py.subagent-conflict-<hex>`, worker refused. |
| c4 late in-place write through an fd opened before the run | lost (R7-2). |
| h hardlinked baseline (nlink 2), edit; h2 delete | applied; partner `orig` intact; no leftover. |
| r / r2 put-back link failing | data only under `.hold`, silent (R7-1). |
| x exFAT | everything refused, nothing lost (R7-3). |
| k SIGKILL with a `.hold` out; k2/k3 next runs | `.hold:orig` and `.tmp:worker` left; next runs list the hold in `leftovers` and refuse the write; hold never swept. |
| earlier probes r.py A-G (directory targets, secrets, planted names, symlink dst) | unchanged, safe. |
| r6.py restore/TOCTOU set, r7.py new-file race set | still safe: EEXIST refusals, no symlink follow, conflict file instead of overwrite when the old name is taken. |

## RR-P1a-1: can it be closed?

Yes, with a bound. Closed: the new-file race (round 6) and the drift window for every baseline file the worker edits, renames or deletes: a changed, replaced, recreated or missing file is refused with the host data kept (c2, c2b, c3; and exact-name checks happen on a held, un-writable-by-name inode). Remaining bound, low: (1) a host process that already holds an open fd on a baseline file and writes in place during the copy window loses those bytes (R7-2; fix is a re-check before the final unlink); (2) a hard stop mid-act leaves host data under a visible `.hold` name that is reported only by a later run touching that directory (R7-4); (3) a failed put-back leaves the same state silently (R7-1). None loses data outright; each leaves it recoverable. Recommend closing RR-P1a-1 and opening a smaller entry for R7-1/R7-2 (owner P1a, fix: restore-failure reporting and the pre-unlink re-hash, expiry at the next review).
