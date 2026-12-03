# Code Review (Round 11): P1a-fix4 (`src/subagent/staging.py`)

Scope: `5203367..3905f55` (`src/subagent/staging.py`) — N10-1/N10-3 fixes, hard-link probe, no-hardlink put-back.

## Verdict: APPROVE (0 blocking, 2 non-blocking) — **RR-P1a-1 can close**

## 1. Prior Findings (N10-1..N10-3)
- **N10-1 — CLOSED** (`src/subagent/staging.py:578-681,1342,1359-1394`): `_copy_file_no_replace` no longer unlinks `dst_name` on failure; `created[0]` marks exposure so callers report possible partials in `report.leftovers` (`L778-779,810-811,1374-1375,1391-1392`), and `_link_probe` (`L623-648,673-674`) prevents a single-target `EPERM`/`ENOTSUP` from triggering the copy fallback on hardlink-capable volumes.
- **N10-2 — OPEN (non-blocking)** (`src/subagent/staging.py:602-616`): on no-hardlink volumes, a hard crash (`SIGKILL`/power loss) mid-copy still leaves a partial/0-byte worker file visible at `parts[-1]` (baseline remains intact in `.hold`; not host data loss).
- **N10-3 — MOSTLY CLOSED (non-blocking)**: (a) `_restore_held` + `_restore_conflict` (`L763-815`) now restore via `_move_no_replace` on no-hardlink volumes and report all leftover names (`L781-784`); (b) `_hold_baseline` (`L840-848`) closes `held.parent_fd` on `BaseException`; (c) `_held_matches` (`L753`) still omits `st_nlink == 1`; (d) `_delete_baseline` (`L870`) still ignores `_link_no_replace`'s leftover return.

## 2. Remaining Host-Data-Loss Paths
- **None for concurrent atomic saves, put-backs, rollbacks, or no-hardlink fallbacks:** every `os.unlink`/`os.replace` operates solely on private `.tmp`/`.linkprobe` names or verified-baseline `.hold` names (never the live target `parts[-1]`).
- **Residual POSIX limit (inherent, non-blocking):** an in-place host write through an already-open writable FD (or another hardlink, `L753`) *after* `_held_matches` (`L755`) and before unlinking `.hold` (`L895,1399`) cannot be detected without mandatory locks.

## 3. Findings

| ID | Sev | File:Line | Issue | Fix |
|---|---|---|---|---|
| N11-1 | non-blocking | `src/subagent/staging.py:602-616` | Hard crash (`SIGKILL`) mid-`_copy_file_no_replace` on a no-hardlink volume (FAT/exFAT) leaves a partial/0-byte file at `parts[-1]` while baseline stays in `.hold`. | Optional: use `renameatx_np(RENAME_EXCL)` / `renameat2(RENAME_NOREPLACE)` where available. |
| N11-2 | non-blocking | `src/subagent/staging.py:76-78,630,645,753,870` | Minor hygiene: crash-left `.linkprobe` (`L630`) is not skipped by `_own_entry_name` or swept by `_STALE_TEMP_RE`; `L753` omits `st_nlink == 1`; `L870` ignores `_link_no_replace` return value. | Match `.linkprobe` in `_own_entry_name`/`_STALE_TEMP_RE`; optionally check `st_nlink == 1` and propagate `L870` leftover. |

## 4. Residual RR-P1a-1
**Can close.** All concurrent host atomic-save destruction windows are closed across both hardlink-capable and no-hardlink volumes; document the POSIX open-FD in-place write limit alongside closure.
