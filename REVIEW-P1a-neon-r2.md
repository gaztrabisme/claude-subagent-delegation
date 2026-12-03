# Security Re-Review (Round 2): P1a Staging (`src/subagent/staging.py`)

Re-reviewed `src/subagent/staging.py` against `REVIEW-P1a-neon.md` (B1–B6) and `tests/p1a_staging/CONTRACT.md` under the coordinator's acceptance bar (no live-worker races during `copy_out`; `copy_in` source is the owner's repo).

## 1. Round-1 Findings (B1–B6)

- **B1 — CLOSED.** `staging.py:36-38, 310-311, 589-595, 602-604`: `_casefolded_name` (NFC + `casefold`) blocks `.git` and `.subagent` at any segment/case and `AGENT_INSTRUCTION_FILES` at any depth/case.
- **B2 — CLOSED (on macOS v1 host).** `staging.py:370-392, 399-401, 410-417, 531, 537-538`: `_scan_staged` is iterative, checks `info.st_size > max_file_bytes` before opening/hashing (stopping sparse-file DoS), validates UTF-8 on names and symlink targets, and records `OSError` in `refused`. (Residual: `_glob_match` remains recursive; see §3.)
- **B3 — NOT CLOSED.** FIFO hang (`staging.py:409, 414, 419, 529, 536, 542`) and `st_nlink == 1` (`staging.py:530`) are closed, and live-worker races are out of scope. However, `copy_out` (`staging.py:522-536`) still reads report files via path string `raw = staged / rel` with `os.lstat(raw)` + `os.open(raw, O_RDONLY | O_NOFOLLOW | O_NONBLOCK)`, which only checks the leaf and **follows an intermediate symlink**.
  - **Concrete hostile staged tree (static, no race):** `staged/.subagent -> /host/dir` where `/host/dir/result.json` (or `test_change_request.md`) is a host regular file (`st_nlink == 1`, `<= 64 KiB`, e.g., another project's `.subagent`).
  - **Impact / rule defeated:** `copy_out` follows `staged/.subagent` outside `staged`, exfiltrates the host file's bytes into `report.result_json`, and omits `.subagent/result.json` from `report.refused`, defeating `CONTRACT.md:67`.
  - **Fix:** Pin `staged_fd = os.open(staged, _DIR_FLAGS)`, open `.subagent` via `openat` with `_DIR_FLAGS` (`O_DIRECTORY | O_NOFOLLOW`, refusing report paths if `.subagent` is a symlink/non-dir), then open the leaf with `dir_fd` + `O_NOFOLLOW | O_NONBLOCK`.
- **B4 — CLOSED (with regression N1 below).** `staging.py:458-488`: `_apply_write` writes to an `O_CREAT | O_EXCL | _NOFOLLOW` temp file in `parent_fd`, cleans up on error, and swaps via `os.replace` (preserving hard-linked `dst` inodes and avoiding partial truncation); `staging.py:465, 473` masks mode with `& 0o777` (stripping SUID/SGID/sticky).
- **B5 — CLOSED.** `staging.py:46-51` covers `sk-` with `-`/`_` (Anthropic/OpenAI), `gh[pousr]_`, `github_pat_`, `AIza`, `xox[baprs]-`, `npm_`; `staging.py:113-128` strips trailing `/` (excluding worktree/submodule `.git` files) and uses `casefold`; `staging.py:162-180, 187, 202-203` excludes hard links to excluded files (e.g., `ln .env notes.txt`).
- **B6 — CLOSED (under the bar).** `staging.py:150-151, 220-226`: `info.st_size > remaining` and per-chunk `total > max_bytes` stop unbounded pre-quota scans of sparse files. Two-pass `_collect` + `_copy_items` (`staging.py:298-299`) is out of scope for the owner's own repo.

## 2. New Blocking Findings

- **N1 — `_apply_write` (regression from B4) and `_apply_delete` clobber leaf symlinks in `dst` (`staging.py:476-481, 498`).**
  - **Defect:** Replacing `O_NOFOLLOW` writes with `os.replace(temp_name, parts[-1], ...)` dropped leaf-symlink refusal: POSIX `renameat` silently overwrites a symlink leaf in `dst` instead of raising `ELOOP` (`_apply_delete` at line 498 likewise unlinks a symlink leaf without `lstat`).
  - **Concrete hostile staged tree:** `dst` contains an internal symlink `dst/link.txt -> real.txt` (in `baseline`) or external symlink `dst/ext.txt -> /outside/x` (not in `baseline`). Hostile staged tree writes a regular file at `staged/link.txt` or `staged/ext.txt` (or deletes `staged/link.txt`).
  - **Impact / rule defeated:** With `allowed_write_paths=["**"]`, `copy_out` overwrites/deletes the symlink in `dst` and reports the path in `report.applied` instead of `report.refused`, defeating `CONTRACT.md:72` (every component in `dst`, intermediate and leaf, must be refused if symlinked).
  - **Fix:** Check `os.lstat(parts[-1], dir_fd=parent_fd)` before `os.replace` and `os.unlink`; refuse if `stat.S_ISLNK(st.st_mode)`.
- **N2 — `scan_refused` baseline files are misclassified as deletes and deleted from `dst` (`staging.py:376-429, 516-518, 572-577, 622-631`).**
  - **Defect:** `_scan_staged` omits refused entries (files `> max_file_bytes`, non-UTF-8 symlinks, FIFOs, `chmod 000` files/dirs) from `found`. `copy_out` (`staging.py:575-577`) then sees `current.get(rel) is None` for those `baseline` entries and queues them as deletes.
  - **Concrete hostile staged tree:** `baseline` contains `src/app.py`; `allowed_write_paths=["src/**"]`, `max_file_bytes=100`. Hostile staged tree replaces `staged/src/app.py` with a 200-byte regular file, `ln -s $'\xff' staged/src/app.py`, a FIFO, or `chmod 000 staged/src/app.py` (or `chmod 000 staged/src`).
  - **Impact / rule defeated:** `copy_out` **deletes `dst/src/app.py`** and adds `"src/app.py"` to both `report.applied` and `report.refused`, defeating `CONTRACT.md:68` (symlink replacing baseline entry refused) and `CONTRACT.md:70` (oversized file refused).
  - **Fix:** In `copy_out:573`, skip any `rel` in `scan_refused` or under a directory prefix in `scan_refused`.

## 3. Non-Blocking Notes

- `_excluded_inodes` (`staging.py:162-180`) recurses into `.git/` and `.subagent/` without propagating exclusion to children, so it walks `.git/objects/` unnecessarily while missing hard links to files *inside* excluded dirs (e.g., `ln .git/config notes.txt`).
- `_glob_match` (`staging.py:314-338`) is still recursive; on Linux (`PATH_MAX=4096`), a >1,000-deep staged path can raise `RecursionError` (macOS hits `ENAMETOOLONG` in `_scan_staged` first). Make it iterative.
- `_apply_write` masks to `& 0o777` (`staging.py:465, 473`), allowing world-writable `0o777` (`& 0o755` is safer), and creates parent dirs (`staging.py:454`) before opening `source_fd` (`staging.py:459`).
- If `max_file_bytes < REPORT_FILE_CAP_BYTES`, `_scan_staged` adds valid report files to `report.refused` even though `copy_out` populates `report.result_json`.
- `staging.py:50` requires 10+ chars after `xox[baprs]-` (`CONTRACT.md:55` specifies `xox[bap]-`); `_NOFOLLOW = getattr(os, "O_NOFOLLOW", 0)` (`staging.py:55`) should fail closed if absent.

## Verdict

REVISE — Blocking: B3 (intermediate symlink `staged/.subagent` followed out of `staged` when reading report files), N1 (`_apply_write`/`_apply_delete` clobber leaf symlinks in `dst` instead of refusing per `CONTRACT.md:72`), N2 (`scan_refused` baseline paths deleted from `dst` instead of refused per `CONTRACT.md:68,70`).
