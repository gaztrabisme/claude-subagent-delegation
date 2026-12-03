# Security Re-Review (Round 8): P1a-fix2 r10, atomic rename hold, reviewer: Claude (Sonnet 5.5)

Scope: `git diff 23be756 5203367 -- src/subagent/staging.py` (tip 3baba3f): `_hold_target` is now one `os.rename` to `.hold` (symlink refused); `_restore_held` returns `(restored, leftover)` and uses `_link_no_replace`; `_delete_baseline` re-links the baseline, holds it again and re-hashes before removal; commits go private temp -> `commit_name` -> `_move_no_replace` (hard link, or exclusive create + copy when the volume has none), with `committed` set as soon as the name exists and no `os.replace` after a link; failed put-backs go to `report.leftovers`; `copy_in` skips our own `.tmp`/`.hold` names. Probes: /private/tmp/claude-501/p1a-probe-r5/r10.py, r11.py (new), earlier r.py to r8.py behaviours re-checked; a real msdos (FAT32) image and the case-sensitive APFS image.

## Verdict: APPROVE (0 blocking)

Neon's N9-1 and N9-2 are closed: with the target held by a single atomic rename, a host atomic save at any step of the hold, of a write, or of a delete ends with the host file in place or kept under a visible name, never deleted. The R7 findings I raised are fixed (hard-link need, silent put-back failures, `.hold` staged by `copy_in`) except the in-place writer on the edit path. Everything that follows is non-blocking.

## Findings

| ID | Sev | Where | What goes wrong | Repro | Fix |
|---|---|---|---|---|---|
| R8-1 | non-blocking | `_copy_file_no_replace` (no-hard-link volumes only) | The fallback creates the final name with `O_EXCL` and then copies into it. A hard stop (SIGKILL, power loss) mid-copy leaves a truncated file at the final name, with no marker; the complete content stays in the stale `.tmp`. The next run refuses the path ("File exists") and leaves the truncated file. The cleanup on a `BaseException` unlinks the target by name, which in a narrow window could remove a host file that atomically replaced our partial one. | probe r11, FAT and a forced fallback: `new.bin` 1.5 MB of 3 MB at the final name, `.tmp` 3 MB; next run "File exists". | Do not fill the final name. Check the target is absent, then `rename` the complete private temp (or use `renamex_np`/`RENAME_EXCL` when available), accepting a microsecond check-then-rename window on such volumes. |
| R8-2 | non-blocking | `_restore_held` on a no-hard-link volume | The put-back uses the link-only move, so on FAT a host edit that conflicts (or any rollback) leaves the host file under `.<pid>.<hex>.hold` instead of its own name. It is reported (reason and `leftovers`) and nothing is lost, but the host file is missing at its path until someone renames it. | probe F2 (FAT host edit during the run): `keep.txt` gone, `.….hold:HOSTEDIT`, leftovers lists it. | Use `_move_no_replace` (fallback copy-no-replace or an existence check plus rename) in `_restore_held`. |
| R8-3 | non-blocking | edit path: final `os.unlink(held.name)` after commit | Unchanged from R7-2 for edits: a process that already holds an open fd and writes in place after the hash loses those bytes when the hold is unlinked. The delete path is now covered: it re-links and re-hashes, so the same late write is detected and the file restored with the host bytes. | probe c4 (edit): `foo.py:worker`, `LATE-APPEND` lost, nothing reported. Probe D (delete): refused, `foo.py` restored with the appended bytes. | Re-hash (or compare size, mtime and inode) the held file just before unlinking it on the edit path too; keep it as a conflict name on mismatch. |
| R8-4 | non-blocking | `_delete_baseline` | The return value of `_link_no_replace` (the held name when its source unlink failed) is ignored, so a leftover `.hold` hard link is not added to `leftovers` (a later run still lists it, only if it touches the directory). | by inspection. | Pass it to `note_leftover`. |
| R8-5 | non-blocking | `_NO_HARDLINK_ERRNOS` contains `EPERM` | A link refused with `EPERM` for another reason (immutable flag, restricted directory) is treated as "no hard links" and falls through to the copy path. The copy path still uses `O_EXCL`, so nothing is overwritten. | by inspection. | Probe `link` once per volume instead of trusting the errno. |
| R8-6 | non-blocking | FAT, macOS | The host's AppleDouble sidecars (`._keep.txt`, `._sub`, ...) appear next to every file written on the msdos volume; they are the OS's, not the tool's, and copy_in/copy_out ignore them. Noted only because r10 relies on that. | probe F. | None. |
| R8-7 | non-blocking | carry-over | R4-3, R5-1, R5-2, R5-3, R6-3 (sweep matches by name), R6-5, C2-C11. | n/a | n/a |

## Probes

| Probe | Result |
|---|---|
| c2 host edit during the run | refused "changed on host since copy_in", host content kept. |
| c3 host recreates the target after the hold | EEXIST at the commit, host file kept at the target, baseline kept as `foo.py.subagent-conflict-<hex>`, listed in `leftovers`. |
| c4 late in-place write on the edit path | lost (R8-3). |
| A host atomic save just before the hold | the hold takes the host file, hash mismatch, put back; host content at the target. Safe. |
| B host atomic save right after the hold (target absent) | commit link refused, host file kept, baseline kept as a conflict name. Safe. |
| C delete: host atomic save before the second hold | second hold takes the host file, mismatch, put back, delete refused. Safe. |
| C2 delete: host atomic save after the first hold | refused, host content kept. Safe. |
| D delete: late in-place write between hash and removal | refused, file restored with the appended bytes. Safe. |
| E/r11 SIGKILL mid exclusive-create copy (forced fallback on APFS, and real FAT) | truncated final-name file plus full `.tmp` (R8-1); no baseline lost. |
| F FAT edit, delete, new, new in subdirectory | all applied; (F2) host edit refused with the host file kept under a `.hold` name (R8-2); (F3) host creating the target in the window refused "File exists", host file untouched. |
| earlier r.py/r6/r7 sets (directory targets, planted names, symlinks, race on new files, case folds) | unchanged, safe. |

## RR-P1a-1: can it be closed?

Yes. The host-change windows are now closed on every path the apply uses: a changed, replaced, recreated, missing or atomically saved baseline file is refused with the host data kept at its name or under a visible, reported name (c2, c3, A, B, C, C2, D, F3), and the new-file race is refused by an exclusive create or link. Remaining bound, low and recoverable: (1) a process with a pre-opened fd writing in place into a baseline file the worker edits loses those bytes (R8-3, fix: a pre-unlink re-check); (2) on volumes without hard links, a hard stop mid-copy leaves a truncated file at the final name next to the complete `.tmp` (R8-1) and conflict put-backs stay under a `.hold` name (R8-2). Neither is an escape, an overwrite of host data, or a silent loss without a trace for data that exists elsewhere. Suggest closing RR-P1a-1 and registering R8-1 to R8-3 as one low entry (owner P1a, fix: rename-based commit and restore on no-link volumes, pre-unlink re-hash on edits), expiry at the next review.
