# Code Review (Round 12): P1a-fix3 (`src/subagent/staging.py`)

Scope: `3905f55..66efeb3` (`src/subagent/staging.py`) — pre-unlink hold re-hash (`_held_still_matches`/`_finish_held`), stale-`.tmp` partial reporting, probe sweep/skip, real refusal reasons.

## Verdict: APPROVE (0 blocking, 2 non-blocking) — **RR-P1a-3 can be classed Low (bounded)**

## 1. Prior Findings (N11-1..N11-2)
- **N11-1 — MITIGATED / OPEN (non-blocking)** (`src/subagent/staging.py:610-624,1377-1384,1459-1464`): `stale_tmp_dirs` now flags an `EEXIST` new-file refusal in `report.leftovers` when a stale `.tmp` was swept; the underlying `O_CREAT|O_EXCL` crash-partial window on no-hardlink volumes (`L610-624`) remains (non-blocking, no host data loss).
- **N11-2 — CLOSED** (`src/subagent/staging.py:64,68,80-86,945,965-969,1014,1334-1335`): `_PROBE_RE`/`_SWEEP_RE` cover `.linkprobe`/`.probe` in both `copy_in` skip and sweep (without touching `_HOLD_RE`), and `_delete_baseline` (`L945`) now propagates `leftover_first` to `report.leftovers`. (Optional `st_nlink == 1` refusal omitted in favor of `_held_still_matches`.)

## 2. Host-Data-Loss Audit & Window Bound
- **Re-hash (`_held_still_matches`, `L771-800`):** Strictly read-only (`O_RDONLY|_NOFOLLOW|O_NONBLOCK`), fail-closed on any `OSError` (returns `False`, keeping the hold); cannot lose or overwrite data.
- **Put-back of late bytes (`_finish_held` -> `_restore_held`/`_restore_conflict`, `L803-876,945-975,1484-1499`):** Cannot lose or overwrite anything. Uses `_move_no_replace` (never replaces `target` or `conflict`), unlinks `held.name` only after link/copy succeeds, and reports conflict/hold/restored names in `report.leftovers`. On hardlink volumes the original inode stays linked to `conflict`, preserving even subsequent open-FD appends; on no-hardlink volumes (`L683-685`), bytes written before copy EOF are preserved in `conflict` while post-EOF appends hit the unlinked inode.
- **Remaining window & bound:** Reduced from the entire stage+commit I/O window to the **irreducible POSIX `fstat -> unlinkat` gap** (`L793 -> L871`: one `close`, tuple check, `unlinkat` — microseconds, O(1) on nanosecond-mtime FS; on 2s-mtime FAT/msdos, same-size overwrites behind the read cursor during `L792` also escape). Requires an already-open writable host FD on `st_nlink == 1`; all atomic saves and pre-`L793` writes are caught.

## 3. Findings

| ID | Sev | File:Line | Issue | Fix |
|---|---|---|---|---|
| N12-1 | non-blocking | `src/subagent/staging.py:792-800,869-871,683-685` | Irreducible POSIX `fstat -> unlinkat` gap (`L793 -> L871`, microseconds; `L792 -> L871` for same-size writes within 2s mtime on FAT) for an already-open writable FD on `st_nlink == 1` (and post-EOF appends on no-hardlink restore). | Accept as bounded Low residual (RR-P1a-3); no portable POSIX fix without mandatory locks. |
| N12-2 | non-blocking | `src/subagent/staging.py:610-624,1492-1499` | No-hardlink `SIGKILL` partial-file window remains (`L610-624`, mitigated by `L1459-1464`); on a case-sensitive paired rename, late bytes restored to free `old_rel` appear in both `report.applied` (`L1498`) and `report.leftovers` (`L1495`). | Optional: `renameatx_np(RENAME_EXCL)`/`renameat2(RENAME_NOREPLACE)`; skip `report.applied.append(old_rel)` when `not unchanged` restored `old_rel`. |

## 4. Residual RR-P1a-3
**Class as Low (accepted residual), not closed as zero:** bounded to the microseconds between `L793` (`fstat`) and `L871` (`unlinkat`) on nanosecond-mtime POSIX FS (or `L792 -> L871` same-size writes within a 2s tick on FAT), requiring an already-open writable FD on `st_nlink == 1`.
