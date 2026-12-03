# Code Review (Round 10): P1a-fix3 (`src/subagent/staging.py`)

Scope: `23be756..5203367` (`src/subagent/staging.py`) — atomic hold rename, post-link commit fix, no-hardlink fallback, leftover reporting.

## Verdict: REVISE (1 blocking, 2 non-blocking) — **RR-P1a-1 cannot close until N10-1 is fixed**

## 1. Prior Findings (N9-1..N9-4)
- **N9-1 — CLOSED** (`src/subagent/staging.py:639-693`): `_hold_target` now uses one atomic `os.rename(parts[-1], name)` (`L681-686`) and refuses `S_ISLNK` (`L662-664`).
- **N9-2 — CLOSED** (`src/subagent/staging.py:1191-1207,1266-1307`): `os.replace` (`L1269`) only renames private `.tmp` names before commit; `committed = True` (`L1282`) follows `_move_no_replace`; `rollback_write` never unlinks `parts[-1]`.
- **N9-3 — OPEN (non-blocking)** (`src/subagent/staging.py:709,822,1312`): `_held_matches` still omits `st_nlink == 1`; post-hash in-place host writes via open writable FD (POSIX limit) or another hardlink are undetected before unlinking `.hold`.
- **N9-4 — PARTIALLY CLOSED (non-blocking)** (`src/subagent/staging.py:719-746,771-775,789-827`): conflict move now uses `_link_no_replace` (`L735`), failed put-backs return `held.name` to `report.leftovers` (`L741,745,1180,1236,1249,1292`), and `_delete_baseline` closes `held.parent_fd` in `finally` (`L827`), but `_hold_baseline` (`L771-775`) still leaks `held.parent_fd` (and skips restore) on `BaseException`.

## 2. Host-Data-Loss Window Audit
- **Exclusive-create fallback (`L578-636`):** **Blocking race (N10-1).** `_copy_file_no_replace` creates the live target `dst_name` (`L592`) and on any `BaseException` (`ENOSPC`/`EIO`, `fchmod` `EPERM`/`ENOTSUP` on FAT/SMB, `KeyboardInterrupt`) runs `os.unlink(dst_name)` by name (`L608`), permanently deleting a host atomic save that replaced `dst_name` mid-copy. A hard crash (`SIGKILL`) mid-copy (`L599-604`) also leaves a 0-byte/truncated worker file visible at `parts[-1]` (baseline survives in `.hold`, though next `copy_in` skips `.hold` at `L199,227` and snapshots the truncated file) (N10-2).
- **Hold rename (`L681`) -> hash (`L711`):** Safe for host atomic saves (`parts[-1]` is absent, so a host save lands at `parts[-1]` and hits `EEXIST` at `L1279`/`L797`, staying untouched). A host swap to a directory between `L652` and `L681` renames the dir to `.hold`; `_restore_held` fails `os.link` (`EPERM`) and leaves the dir intact in `.hold` + `report.leftovers` (displaced, not deleted). Post-hash open-FD writes remain a POSIX limit (N9-3).
- **Put-back path (`_restore_held`, `L719-746`):** Never destroys data or overwrites `target`/`conflict`, and leaves `held.name` intact + reported on failure. However, on no-hardlink volumes it never falls back from `_link_no_replace`, stranding every restored host edit in `.hold` (N10-3); `L742` (`duplicate or conflict`) can also omit `conflict` from `leftovers` if unlinking `held.name` fails.

## 3. Findings

| ID | Sev | File:Line | Issue | Repro | Fix |
|---|---|---|---|---|---|
| N10-1 | blocking | `src/subagent/staging.py:592-609` | `_copy_file_no_replace` creates live target `parts[-1]` (`L592`) then runs unchecked `os.unlink(dst_name)` (`L608`) on error/`BaseException`, destroying a concurrent host atomic save. | No-hardlink FS (`EPERM`/`ENOTSUP` on `os.link`): host runs `os.replace(tmp, "a.py")` during `L599-604`; `L603` (`ENOSPC`) or `L604` (`fchmod` `ENOTSUP`) raises -> `L608` deletes host's `"a.py"`. | Use atomic no-replace rename (`renameatx_np`/`RENAME_EXCL` on macOS, `renameat2`/`RENAME_NOREPLACE` on Linux) or refuse when unsupported; never `unlink(dst_name)` by name after exposing it. |
| N10-2 | non-blocking | `src/subagent/staging.py:592-604` | Hard crash mid-`_copy_file_no_replace` leaves a 0-byte/partial worker file visible at `parts[-1]` (baseline stays in `.hold`, skipped by next `copy_in`). | `SIGKILL` during `L599-604` on no-hardlink FS -> `parts[-1]` is truncated on disk. | Eliminated with N10-1 via atomic no-replace rename (or refusing when unsupported). |
| N10-3 | non-blocking | `src/subagent/staging.py:709,719-746,771-775,797` | Residual hardening gaps: (a) `_restore_held` has no fallback on no-hardlink FS, stranding host edits in `.hold`; (b) `_hold_baseline` (`L771-775`) leaks `held.parent_fd` on `BaseException`; (c) `_held_matches` (`L709`) omits `st_nlink == 1`; (d) `L742`/`L797` can omit a leftover name. | (a) Host edits baseline on FAT -> target vanishes into `.hold`. (b) `KeyboardInterrupt` in `_held_matches` -> fd leak. | (a) Use atomic no-replace rename in `_restore_held`; (b) wrap `L771-774` in `try/except BaseException`; (c) check `st_nlink == 1` or document limit; (d) report both names / check `L797` return. |

## 4. Residual RR-P1a-1
**Keep open until N10-1 is fixed.** On hardlink-capable POSIX filesystems the concurrent atomic-save loss races (N9-1, N9-2) are closed; once N10-1 removes the unchecked `unlink(dst_name)` fallback, **RR-P1a-1 can close** (with the POSIX open-FD in-place write limit documented).
