# Security Review: P1a Staging (`src/subagent/staging.py`)

Reviewed `src/subagent/staging.py` against `tests/p1a_staging/CONTRACT.md`, `tests/p1a_staging/test_staging.py`, and `wiki/status/isolation-design/SIMPLE-SHAPE.md` (r3 §4 items 1–3).

## Blocking Findings

### B1. Case-insensitive & nested bypass of `.git`, `.subagent`, and agent-file denies (`staging.py:483-497`)
- **Defect:** Lines 483 and 486 only match exact lowercase top-level `.git` / `.subagent`; line 495 matches `AGENT_INSTRUCTION_FILES` case-sensitively.
- **Attack (macOS APFS, v1 host OS):** With `allowed_write_paths=["**"]` (or `[".*/**"]`), a worker inside the case-sensitive Linux container creates `.GIT/hooks/pre-commit` or `.SUBAGENT/config.toml`. Lines 483/486 miss them; `_open_parent` opens `.GIT` / `.SUBAGENT` via `openat`, which on case-insensitive APFS resolves to `dst/.git` / `dst/.subagent`, achieving host code execution via git hooks or `<project>/.subagent/config.toml`. Likewise, with `allowed_write_paths=["src/**"]` and `allow_agent_files=False`, creating `src/claude.md`, `AGENTS.MD`, or `.MCP.json` bypasses line 495 and is read as `CLAUDE.md`/`.mcp.json` on APFS. On **any OS**, nested `vendor/sub/.git/hooks/pre-commit` or modifying a submodule's `vendor/sub/.git` pointer file bypasses top-level-only line 483.
- **Fix:** Refuse if any segment has `part.casefold() in {".git", ".subagent"}` (NFC-normalized) and compare `parts[-1].casefold()` against casefolded `AGENT_INSTRUCTION_FILES`.

### B2. Hostile staged tree crashes or wedges `copy_out` (`staging.py:306-319, 340-369, 458`)
- **Defect:** `_scan_staged` hashes every regular file to EOF before checking `max_file_bytes` / `REPORT_FILE_CAP_BYTES`, recurses without depth bound, encodes symlink targets with strict UTF-8, and does not catch `PermissionError` / `OSError` in `os.scandir`, `_hash_file`, or `_read_report`.
- **Attack:** (1) `truncate -s 1T staged/.subagent/result.json` (0 disk blocks in container, evades disk quota) forces `_hash_file` (line 363) to hash 1 TiB of zeroes, hanging host `copy_out`. (2) `chmod 000 staged/x` or `chmod 000 staged/dir` raises uncaught `PermissionError`. (3) `ln -s $'\xff' staged/bad` raises uncaught `UnicodeEncodeError` at line 354. (4) A 1,100-deep directory triggers `RecursionError` in `visit()` (line 361) and `_glob_match()` (line 278). All abort `copy_out` before returning a report.
- **Fix:** Walk `staged` iteratively via `dir_fd`; cap `_hash_file` reads at `max_file_bytes + 1` (skip hashing `REPORT_FILE_PATHS`); use `os.fsencode(target)` for symlink digests; make `_glob_match` iterative; convert per-entry `OSError` (including in `_read_report`) into `report.refused[rel]`.

### B3. Path-based reads from hostile `staged` enable TOCTOU, FIFO hang, and report-contract bypass (`staging.py:309, 322-337, 395-410`)
- **Defect:** `_hash_file`, `_read_report`, and `_apply_write` call `os.open(path_str, O_RDONLY | O_NOFOLLOW)` on path strings rather than walking a pinned `staged_fd` with `openat`/`O_DIRECTORY | O_NOFOLLOW`, omit `O_NONBLOCK` + `fstat` `S_ISREG`, omit `st_nlink == 1` on report files (`SIMPLE-SHAPE.md` §4 item 2), and do not enforce `max_file_bytes` or re-verify `sha256` during `_apply_write`.
- **Attack:** If `staged` is raced (e.g., lingering container process), swapping `staged/sub` -> symlink to `/Users/host/.ssh` (or `staged/.subagent` -> `/etc`) after `_scan_staged` bypasses leaf-only `O_NOFOLLOW` and copies host secrets into `dst` or `report.result_json`. Swapping a staged file with a FIFO blocks `os.open` forever. Growing a file after `_scan_staged` writes unbounded bytes into `dst`. Even without a race, hard-linking `staged/.subagent/result.json` to another staged file bypasses the `st_nlink == 1` requirement.
- **Fix:** Pin `staged_fd = os.open(staged, _DIR_FLAGS)`, traverse every component via `openat` + `O_NOFOLLOW`, open leaves with `O_RDONLY | O_NOFOLLOW | O_NONBLOCK`, `fstat` for `S_ISREG` (plus `st_nlink == 1` for reports), and enforce `max_file_bytes` + verify `item.sha256` while streaming in `_apply_write`.

### B4. `copy_out` mutates hard-linked `dst` files in place, truncates on error, and copies SUID/SGID bits (`staging.py:397-419`)
- **Defect:** For modified files (`create=False`), `_apply_write` uses `O_WRONLY | O_CREAT | O_TRUNC | _NOFOLLOW` directly on the target inode and calls `os.fchmod(dest_fd, stat.S_IMODE(item.mode))` (`0o7777`).
- **Attack:** (1) If an allowed file in `dst` is hard-linked (`st_nlink > 1`) to a file outside `allowed_write_paths` or outside `dst`, `O_TRUNC` overwrites the shared inode in place. (2) Any read/write error mid-stream leaves the existing `dst` file truncated/corrupted even though the change is recorded in `report.refused`. (3) A hostile worker setting mode `0o4755`/`0o2755`/`0o777` in `staged` plants SUID/SGID or world-writable files in `dst`.
- **Fix:** Write to a unique temp file (`O_CREAT | O_EXCL | O_NOFOLLOW`) in `parent_fd`, mask permissions to `item.mode & 0o755` (strip `0o7000` and world-write), verify target in `parent_fd` via `lstat` is not a symlink or directory, then `os.replace(..., src_dir_fd=parent_fd, dst_dir_fd=parent_fd)`.

### B5. `copy_in` leaks secrets: `sk-` misses Anthropic/OpenAI keys, worktree `.git` & APFS-case excludes bypassed, hard links missed (`staging.py:18-45, 106-120, 161-192`)
- **Defect:** (1) Line 42 `rb"sk-[A-Za-z0-9]{20,}"` disallows `-`/`_` (unlike `src/subagent/secrets.py:10`), so real Anthropic (`sk-ant-api03-...`) and OpenAI (`sk-proj-...`) keys do not match; also misses `gh[ousr]_`, `github_pat_`, `AIza`, `npm_`, `xox[rs]-`. (2) Lines 19–20 & 111–113 require `is_dir=True` for `.git/` and `.subagent/`, so `.git` regular files in git worktrees/submodules are copied into `staged`. (3) Lines 116–118 use `fnmatchcase`, missing case variants on APFS. (4) Lines 164–192 never record `(st_dev, st_ino)` of excluded files.
- **Attack:** Any non-excluded or renamed file (`.npmrc.bak`, `config.toml`, `env.local`), APFS case variant (`.ENV`, `.NPMRC`, `.NETRC`, `Credentials.json`, `.GIT/`), or hard link (`ln .env notes.txt`) carrying `sk-ant-...`, `sk-proj-...`, `npm_...`, or `DATABASE_URL` passes both exclusion and secret scan into the container. In a git worktree/submodule, `.git` is copied in verbatim.
- **Fix:** Allow `[A-Za-z0-9_-]` in `sk-` and align patterns with `secrets.py` (plus `github_pat_`, `npm_`); exclude `.git` and `.subagent` regardless of file type; match `DEFAULT_EXCLUDES` case-insensitively (`casefold`); collect excluded `(st_dev, st_ino)` pairs and exclude/refuse any hard link sharing an excluded inode.

### B6. `copy_in` scan-then-copy TOCTOU and unbounded pre-quota scan (`staging.py:130-149, 186-189, 216-242, 261-262`)
- **Defect:** `_collect` scans/hashes every file and closes it; `_copy_items` later re-opens `item.source` by path string (leaf-only `O_NOFOLLOW`) and copies without re-scanning, checking `sha256`, or checking `quota_bytes`. Also `_scan_file` reads each file to EOF before `_collect` checks `total > quota` (line 188).
- **Attack:** A concurrent edit (or ancestor symlink swap) in `src` between `_collect` and `_copy_items` copies unscanned secrets into `staged` with a stale baseline `Manifest`. A huge sparse file in `src` is read completely before `QuotaExceeded` fires.
- **Fix:** Traverse `src` via `dir_fd` (`_DIR_FLAGS`) and copy-while-scanning in a single pass per fd, checking `total > quota` per chunk (relying on `_remove_tree` cleanup on any error).

## Non-Blocking Findings

### NB1. Leaf-symlink delete contract mismatch & `dst` parent-dir litter (`staging.py:393, 425-433`)
- **Issue:** `_apply_delete` unlinks a symlink leaf in `dst` instead of refusing it (`CONTRACT.md:72` requires refusing if any component, including leaf, is a symlink; `unlink` never follows the link so nothing outside `dst` is touched). `_apply_write` creates parent directories at line 393 before opening `item.source`, leaving empty directories in `dst` if `source_fd` fails.
- **Fix:** Check `os.lstat(parts[-1], dir_fd=parent_fd)` and refuse `S_ISLNK` on delete; open/validate `source_fd` before `_open_parent(..., create=True)`.

### NB2. Special files & empty dirs in `staged` silently skipped (`staging.py:352-367, 449-456`)
- **Issue:** `_scan_staged` ignores FIFOs, sockets, and devices without adding them to `report.refused`. A worker placing a FIFO or empty dir at `.subagent/result.json` silently yields `None` with no refusal entry; replacing a baseline file with a FIFO is misclassified as a delete (still gated by `allowed_write_paths`).
- **Fix:** Record non-regular, non-dir, non-symlink entries (and directory report paths) explicitly in `report.refused`.

### NB3. Directory-replaced-by-file partial application (`staging.py:478, 512-524`)
- **Issue:** Applying `sorted(changes)` attempts create `"src/foo"` before delete `"src/foo/bar.py"`. `"src/foo"` fails with `EEXIST` against the directory, then `"src/foo/bar.py"` is deleted, leaving an empty dir and partial state.
- **Fix:** Process deletes deepest-first (or refuse dir/file type swaps cleanly) before creates.

### NB4. Defensive hardening & contract edges (`staging.py:48, 170-182, 210, 251, 300-303, 328`)
- `copy_in` copies absolute internal symlinks verbatim (leaking host paths into `/workspace`); reject or relativize them.
- `dst.is_dir()` (line 251) follows symlinks before writing/`_remove_tree`; open `dst` with `_DIR_FLAGS` to reject symlinked `dst`.
- `_NOFOLLOW = getattr(os, "O_NOFOLLOW", 0)` (line 48) silently disables protection if `O_NOFOLLOW` is absent; fail closed instead.
- `_valid_rel` (line 300) permits `\x00` (raises `ValueError` instead of refusing on a tampered `Manifest`); `_read_report` (line 328) allocates `1 << 20` per read despite the 64 KiB cap; `_collect`/`_remove_tree` are recursive (lines 182, 210); `copy_in` does not count symlinks toward `quota_bytes`.
- Note on `SIMPLE-SHAPE.md` §4 item 2: `staging.py` returns raw untrusted `bytes` for report files per `CONTRACT.md:35-36`; callers must enforce UTF-8/JSON-schema validation and `secrets.redact()` before forwarding to orchestrator/reviewers.

## Verified Controls
- `copy_in` scans binary files without NUL-byte skipping, uses a 128-byte chunk overlap, omits matched secret text from `SecretFound`, and cleans `dst` via `_remove_tree` on error.
- `copy_out` uses per-component `openat` + `O_DIRECTORY | O_NOFOLLOW` for intermediate `dst` directories and rejects `..` / absolute paths and `baseline` tampering.

## Verdict

REVISE — Blocking: B1 (case-insensitive & nested `.git`/`.subagent`/agent-file bypass in `copy_out`), B2 (sparse-file hash DoS & uncaught `PermissionError`/`UnicodeEncodeError`/`RecursionError` in `copy_out`), B3 (path-based reads from hostile `staged` TOCTOU/FIFO hang/missing `st_nlink == 1` & post-scan size/hash check), B4 (hard-linked `dst` overwrite via `O_TRUNC`, partial truncation on error, and SUID/SGID mode copy), B5 (`copy_in` `sk-` regex misses Anthropic/OpenAI keys, worktree `.git` & APFS-case exclude bypasses, hard-linked secret files), B6 (`copy_in` scan-then-copy TOCTOU & unbounded pre-quota scan).
