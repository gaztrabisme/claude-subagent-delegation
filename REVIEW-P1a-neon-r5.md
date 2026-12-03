# Security Re-Review (Round 5): P1a Staging (`src/subagent/staging.py`)

Scope: `081dcff..7a30d3e` (`src/subagent/staging.py`) against `REVIEW-P1a-neon-r4.md` and `tests/p1a_staging_r5/CONTRACT.md`.

## Verdict: REVISE (2 blocking, 2 non-blocking)

## Round-4 Findings Status

- **N4-1: CLOSED** (`src/subagent/staging.py:729,740-746`) — `deleted` tracks only pending deletes; surviving `known` entries whose changes were refused now block colliding writes.
- **N4-2: CLOSED** (`src/subagent/staging.py:716-755`) — `while True` feeds `collided` writes back into `refused_write_folds`, refusing every paired delete in the fold group.
- **N4-3: CLOSED** (`src/subagent/staging.py:717-728,768-790,806-830`) — pre-C1 refused writes in `current`/`scan_refused` hold back matching deletes, and apply-time failures roll back moved-aside entries.

## Mutation-Code Checks

- **Backups/temps left in `dst`**: **Bug (N5-2)** — `_remove_tree_at` double-`rmdir` leaks `.bak`/`.old` directories and remaining siblings on any nested-subdir swap. (Also minor `BaseException` path: N5-4.)
- **Name collision / escape / pre-planted temp clash**: **Safe** — `.<pid>.<16hex>.{tmp,bak,old}` has no `/`, stays confined to `O_NOFOLLOW`-opened `dir_fd`, uses 64-bit `os.urandom(8)` post-container-exit (worker cannot predict), and `_stage_write` uses `O_EXCL` (`L479`).
- **Restore following a symlink**: **Safe** — `L521` and `L827` use `os.rename` with `O_NOFOLLOW`-opened `dir_fd`; `renameat` never follows final-component symlinks.
- **Group ordering & dir-to-file swaps**: **Bug (N5-1, N5-3)** — `_commit_write` wipes arbitrary directories (bypassing allowlist, agent-file, exclude, symlink, and APFS cross-case protections), and cross-case `A/b.py` + `a` writes then destroys `A/b.py`.

## Findings

| ID | Sev | Where | What | Repro | Fix |
|---|---|---|---|---|---|
| N5-1 | blocking | `src/subagent/staging.py:513-527,731-746` | `_commit_write` moves aside and recursively deletes *any* directory at `dst/rel` without verifying its contents are all approved deletes, and the fold check ignores file-vs-dir prefixes. Destroys protected/refused files, host-only excluded files, dst symlinks, unchanged APFS baseline subtrees, and freshly applied cross-case writes. | (a) `dst` has `sub/CLAUDE.md` (`allow_agent_files=False`, `["**"]`) or `sub/.env` (excluded) or `tests/locked.py` (`["*","src/**"]`): replace `staged/sub` (or `tests`) dir with a file -> `_commit_write` deletes the whole directory. (b) APFS `dst` has `sub/keep.py` (untouched); create file `staged/Sub` -> `_commit_write` stats `dst/sub` and wipes `sub/keep.py` (`refused={}`). (c) APFS `dst`: create `staged/A/b.py` + `staged/a` -> `A/b.py` applies first, then `a` deletes `dst/A/b.py`. | Refuse any write whose folded path is a directory prefix of another pending write or surviving `known` path (and vice versa). Before swapping a `dst` dir aside in `_commit_write`, walk it via `O_NOFOLLOW` and refuse unless every descendant is a non-symlink regular file present in approved `under` deletes. |
| N5-2 | blocking | `src/subagent/staging.py:261-262,267,526,832` | `_remove_tree_at` calls `os.rmdir(child)` at `L262` right after the recursive `_remove_tree_at(dir_fd, child)` already removed `child` at `L267`. Raises `FileNotFoundError`, aborting cleanup of remaining siblings and the backup dir itself; `suppress(OSError)` at `L526`/`L832` hides it, leaving `.<pid>.<hex>.bak` (or `.old`) and deleted files in `dst`. | Baseline `dst` has `p/a/x.txt` and `p/b.txt` (`["**"]`). Replace `staged/p` with regular file `staged/p`. `copy_out` reports `p` applied, but `dst/.<pid>.<hex>.bak/` (and un-deleted siblings after `a`) remains in `dst`. | Remove duplicate `os.rmdir(child, dir_fd=dir_fd)` at `L262`. |
| N5-3 | non-blocking | `src/subagent/staging.py:717-728,769-773` | Dir-to-file half-applied refusal: `refused_write_folds` checks exact fold only, so refusing replacement file `p` (symlink/oversized/out-of-glob/collision) still deletes `p/q` in `early`. Also `write_prefixes` (`L769`) is case-sensitive, so deleting `p/q` while writing case-variant `P` puts `p/q` in `early` (lost if `P` fails at apply time). | Baseline `p/q.txt` (`["**"]`); delete `staged/p/` and create symlink `staged/p -> /etc/passwd`. `p` is refused, `dst/p/q.txt` is deleted (violating R5 contract). | Fold-normalize `write_prefixes` (`L769,788,851`) and hold back any pending delete whose folded path starts with `f + "/"` for `f in refused_write_folds`. |
| N5-4 | non-blocking | `src/subagent/staging.py:804-839` | `finally:` rolls back only `if failed is not None:`; a non-`OSError` `BaseException` (e.g. `KeyboardInterrupt`) inside `L805-820` enters `elif backups:`, deleting moved-aside originals and leaving `temp_name` in `dst`. | Interrupt between `_move_aside` (`L810`) and `_commit_write` (`L818`). | Track `committed = False` (set `True` after `_commit_write`) and roll back `if not committed:`. |
