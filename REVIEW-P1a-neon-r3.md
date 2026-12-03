# Security Re-Review (Round 3): P1a Staging (`src/subagent/staging.py`)

Re-reviewed `src/subagent/staging.py` against `REVIEW-P1a-neon-r2.md` (B3, N1, N2) and `tests/p1a_staging/CONTRACT.md` under the round-2 acceptance bar (no concurrent writer during `copy_out`; `copy_in` source is the owner's own repo).

## 1. Round-2 Blocking Findings (B3, N1, N2)

- **B3 — CLOSED.** `staging.py:533-607`: `copy_out` pins `staged_fd` with `O_RDONLY | O_DIRECTORY | _NOFOLLOW` (`535`), opens `.subagent` via `dir_fd=staged_fd` with `O_RDONLY | O_DIRECTORY | _NOFOLLOW` (`542-550`, refusing symlinks and non-directories without traversing out of `staged`), and opens each report leaf via `dir_fd=sub_fd` with `O_RDONLY | _NOFOLLOW | os.O_NONBLOCK` (`558-567`), then `fstat`-verifies `S_ISREG`, `st_nlink == 1`, and `st_size <= REPORT_FILE_CAP_BYTES` (`569-577`) with a cap-bounded read loop (`579-594`).
- **N1 — CLOSED.** `staging.py:458-463, 504-509`: both `_apply_write` and `_apply_delete` call `os.stat(parts[-1], dir_fd=parent_fd, follow_symlinks=False)` (`fstatat` with `AT_SYMLINK_NOFOLLOW`) and raise `OSError("dst entry is a symlink")` on `S_ISLNK` before `os.replace` / `os.unlink`, refusing leaf symlinks (including broken symlinks) in `dst` per `CONTRACT.md:72`.
- **N2 — CLOSED.** `staging.py:529-530, 613-616`: `copy_out` skips any `baseline` path equal to or under a directory prefix in `scan_refused` (`rel == r or rel.startswith(r + "/")`). Oversized files, non-UTF-8 symlinks, FIFOs, and `chmod 000` files/directories replacing baseline entries stay in `report.refused` and are no longer queued as deletes or removed from `dst`.

## 2. New Blocking Findings

None. No concrete hostile staged tree (for `copy_out`) or concrete secret file (for `copy_in`) defeats a rule in `tests/p1a_staging/CONTRACT.md` under the acceptance bar.

## 3. Non-Blocking Notes

- **Unreadable `staged` root (`staging.py:376-379`):** If `os.scandir(staged)` fails (`chmod 000 staged`), `if prefix:` skips adding to `refused`, so `baseline` entries in `allowed_write_paths` appear absent and are deleted from `dst` (not a privilege bypass since the worker can already delete allowed paths, but failing closed on root scan failure is safer).
- **Symlink replacing a baseline directory (`staging.py:393-408, 613-619`):** Replacing `staged/src` with a valid-UTF-8 symlink records `"src"` in `found` (not `scan_refused`); `"src"` is refused while allowed baseline files under `src/` are deleted.
- **Carried over from r2:**
  - `_excluded_inodes` (`staging.py:162-180`) walks `.git/` without propagating exclusion to descendants (unnecessary traversal of `.git/objects/` and misses hard links to files inside excluded dirs like `ln .git/config notes.txt`).
  - `_glob_match` (`staging.py:314-338`) remains recursive (`RecursionError` risk on Linux `PATH_MAX=4096` for >1,000-deep staged paths; macOS hits `ENAMETOOLONG` first).
  - `_apply_write` (`staging.py:454, 471, 479`) masks mode `& 0o777` (allowing world-write; `& 0o755` is tighter) and creates parent dirs before opening `source_fd` (`465`).
  - If a caller sets `max_file_bytes < REPORT_FILE_CAP_BYTES`, `_scan_staged` (`staging.py:410-411`) adds valid report files to `report.refused` even though `copy_out` populates `report.result_json` / `report.test_change_request`.
  - `_NOFOLLOW = getattr(os, "O_NOFOLLOW", 0)` (`staging.py:55`) should fail closed if absent; `xox[baprs]-` (`staging.py:50`) requires 10+ trailing chars vs `CONTRACT.md:55`'s `xox[bap]-`.

## Verdict

APPROVE
