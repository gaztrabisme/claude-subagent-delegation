# P1a review, round 10 (Claude): P1a-fix3, `git diff 3905f55 66efeb3 -- src/subagent/staging.py` (tree e825cb9)

Verdict: **APPROVE**. Blocking findings: 0. RR-P1a-3 can be reclassed **low** with the bound below.

## What changed and what I checked

- `_held_still_matches` re-opens the held inode with `O_NOFOLLOW`, then does fstat, full re-hash and fstat. It requires the same dev, ino, size and mtime_ns before and after, and a digest equal to the manifest.
- `_finish_held` unlinks the hold only on a match. Otherwise `_restore_held` puts the bytes back with a no-replace move or keeps them as `<name>.subagent-conflict-<hex>`. Failures are listed in `leftovers`.
- The edit path and `_delete_baseline` both call it.
- R9-1 (new-file partial) is reported through the swept-tmp directories. R9-2 (probe names skipped and swept) and R9-3 (real copy-error reasons) are in the diff.

## Probes run (r13.py and r14.py under /private/tmp/claude-501/p1a-probe-r5/)

| Probe | APFS | FAT32 (msdos image) | Result |
|---|---|---|---|
| c4 edit: host fd write before the re-check | yes | yes | Worker bytes applied. Host's `origLATE-APPEND` kept as a conflict copy and reported in `leftovers`. Nothing lost, nothing overwritten. |
| c4 fold rename (foo.py to Foo.py) with a late write | yes | - | Same. Worker file at the new name, late bytes in the conflict copy. |
| c4 delete with a late write | yes | - | Refused ("changed on host since copy_in"). File stays at its name with the late bytes. |
| Write exactly between the re-check return and the unlink | yes | - | **Lost silently.** Dst holds only the worker bytes, no `leftovers`. This is the residual window. |
| Window width | yes | - | 0.79 us in-process between the re-check returning and the unlink call (one function return plus the syscall entry). |
| 60 trials, a thread appending through the fd every 20 us | yes | - | 60 of 60 refused at the first hold (drift check). 0 trials lost bytes. A continuously writing host process is caught, not lost. |
| R9-1: SIGKILL mid fallback copy of a 3 MiB new file | - | yes | The next run reports `refused {'new.bin': 'File exists'}` and `leftovers ['new.bin']`. The stale `.tmp` is swept. The truncated partial stays at the name and is reported. |
| FAT edit + delete + new, and host edit during run | - | yes | Applied as expected. The host edit is refused (drift). |

The probe-name sweep and skip (R9-2) I did not re-probe; I rely on the r12 tests (187/187 per the coordinator).

## Findings

| ID | Severity | Where | What | Repro | Fix |
|---|---|---|---|---|---|
| R10-1 | Low, accepted residual (RR-P1a-3) | `_finish_held`, between `_held_still_matches` and `os.unlink(held.name)` | A host process holding a pre-opened fd to the old inode can write in the gap after the final fstat and before the unlink. Those bytes are lost with no report. The worker's file is unaffected. | Patch `os.unlink` to write through the fd when the hold is removed. The write is gone. | None needed in staging. A kernel-level fix would need an immutable flag or lease; out of scope. |
| R10-2 | Info | edit path after commit | When the held bytes changed and the restore returned no leftovers, the code reports only the bare basename (`baseline_rel.rsplit("/", 1)[-1]`), not the relative path. I did not probe a file in a subdirectory. | Read the code. | Report `baseline_rel`. |
| R10-3 | Info | R9-1 partial | A killed-run partial stays at the final name, now reported in `leftovers`. The operator must clear it. | FAT SIGKILL probe. | None. |
| R10-4 | Info | put-back | Verified: the put-back never overwrites. The worker's committed file holds the name, so the old bytes go to a conflict name. No other file was lost or overwritten in any probe. | The c4 probes above. | None. |

## RR-P1a-3: can it close?

Yes, as **low**, not closed outright.

- The old window ran from the first hold to the end of the copy: unbounded in time, so any late in-place write was silently lost. The new re-check turns every such write in that span into a reported conflict copy or a refusal.
- What remains is one return plus one unlink syscall after a full re-hash. I measured 0.79 us in-process. A write must land inside it.
- The actor is a host process that already holds an fd to a baseline file, not the worker. The loss is limited to the bytes written in that gap, to one file at a time, and the worker's content is still applied.
- No credentials, no other agents' data, no network, and git cannot restore it, but the loss needs a deliberately timed writer. A continuously writing process is caught (60 of 60).
- The hold on non-dedicated worktrees can lift to "copy_out on a tree where an unrelated host process keeps files open for writing is a documented low risk with this bound". Keep the register entry open as low, with the owner and an expiry per the residual-risk rule. A probe with a kernel-level fix (an immutable flag) would be needed to remove it entirely.
