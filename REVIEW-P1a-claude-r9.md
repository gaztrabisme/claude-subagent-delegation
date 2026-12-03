# Security Re-Review (Round 9): P1a-fix2 r11, no unlink by name after a failure, reviewer: Claude (Sonnet 5.5)

Scope: `git diff 5203367 3905f55 -- src/subagent/staging.py` (tip 2627c46): `_copy_file_no_replace` no longer unlinks the destination and reports `created`; `_link_probe`; `_move_no_replace(created=)`; `_restore_held` and `_restore_conflict` return a list of names and use `_move_no_replace` (exclusive create + copy without hard links); `_HostChanged.leftovers` (list); `note_path`/`note_leftovers`; held fd closed on every `_hold_baseline` exit. Probes: /private/tmp/claude-501/p1a-probe-r5/r12.py (new), plus the earlier r10/r11 sets; real msdos (FAT32) image and APFS with hard links forced off.

## Verdict: APPROVE (0 blocking)

N10-1 is closed: after any error in the fallback copy nothing is unlinked by name, so a host atomic save that replaced our partial file survives, and the possible partial is listed in `leftovers`. The no-hard-link put-back (my R8-2) now returns the host file to its own name, or to a reported conflict name. The remaining item is the bound I flagged before: a hard stop mid-copy on a no-hard-link volume.

## Findings

| ID | Sev | Where | What goes wrong | Repro | Fix |
|---|---|---|---|---|---|
| R9-1 | non-blocking | `_copy_file_no_replace` after a hard stop | In-process errors are reported, but SIGKILL mid-copy leaves a truncated file at the final name. For a new file the next run only says "File exists" (nothing in `leftovers`), and the truncated file is indistinguishable from a good one; the complete content remains in a stale `.tmp`. For an edit the baseline is left in `.hold` (reported next run) and the truncated copy sits at the name. Only volumes without hard links are affected. | r12: FAT and forced-fallback APFS, `new.bin` 1.5 MB of 3 MB, next run refused "File exists", leftovers `[]`; edit: `keep.txt` truncated, `.hold:k`, leftovers lists the hold. | Commit the complete private temp with a rename after an absence check (or `RENAME_EXCL` where available) instead of filling the final name; or write an intent marker next to the target before the copy and report it next run. |
| R9-2 | non-blocking | `_link_probe` | The probe link `.<pid>.<hex>.linkprobe` is not matched by the sweep or the `copy_in` skip patterns. A stop between its link and unlink, or a failing unlink, leaves a stray hard link that a later `copy_in` stages as an ordinary file. | by inspection (the unlink failure returns `True` and the name stays). | Name it `.tmp` (swept and skipped), or add the shape to `_own_entry_name`. |
| R9-3 | non-blocking | refusal reason for an edit after a copy error | The refused reason says "changed on host since copy_in; previous content kept as ..." even when the cause was an injected write error, because the put-back landed on a conflict name. Data is correct and listed; the wording misleads. | probe S (edit): reason text with a conflict name. | Use a reason that names the real error plus the leftovers. |
| R9-4 | non-blocking | carry-over | R8-3 (late in-place write on the edit path, unchanged), R4-3, R5-1, R5-2, R5-3, R6-3, R6-5, C2-C11. | n/a | n/a |

## Probes

| Probe | Result |
|---|---|
| c2 host edit during the run (APFS, FAT) | refused, host content kept. |
| c3 host recreates the target after the hold (APFS, FAT) | put-back finds the name taken, the baseline goes to `foo.py.subagent-conflict-<hex>` (a copy on FAT), host file kept, listed in `leftovers`. |
| S host atomic save during the fallback copy plus an injected ENOSPC, new file | host file at the name untouched, `new.bin` listed as a possible partial; nothing unlinked. |
| S the same for an edit | host save kept at the name, baseline kept as a conflict name, both listed. |
| kill mid fallback, new file (APFS forced, FAT) | truncated file at the name, `.tmp` complete; next run "File exists", not reported (R9-1). |
| kill mid fallback, edit | truncated worker copy at the name, baseline in `.hold`, next run lists the hold. |
| earlier sets (atomic save before/after each hold step, delete re-hash, new-file races, FAT edit/delete/new) | unchanged, safe. |

## RR-P1a-1: can it be closed?

Yes. No path now deletes, overwrites or hides host data without a trace: every conflict ends with the host file at its name or under a reported conflict or `.hold` name, and no cleanup unlinks the live name. The bound that remains is low and recoverable, one entry for the register: (1) on volumes without hard links, a hard stop mid-copy leaves a truncated new file at its name that the next run does not report (R9-1; the full copy is in the stale `.tmp`); (2) a process holding a pre-opened fd writing in place into a baseline file the worker edits loses those bytes (R8-3). Owner P1a; fixes: a rename-based commit on no-link volumes, a pre-unlink re-hash on edits; expiry at the next review.
