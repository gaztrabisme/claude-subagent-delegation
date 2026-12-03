# Code Review (Round 7): P1a Staging (`src/subagent/staging.py`)

Scope: `2ffd852..035a16e` (`src/subagent/staging.py`) against `REVIEW-P1a-neon-r6.md` and restore-path safety.

## Verdict: APPROVE (0 blocking, 3 non-blocking)

## 1. Round-6 Findings Status
- **N6-1: CLOSED** (`src/subagent/staging.py:455-467,552-564,838-865`) — probe checks `(st_dev, st_ino)` of `old_rel` and `rel` via `_stat_target` (`O_NOFOLLOW`) and refuses distinct inodes with `EEXIST`, holding back `old_rel`; `_rename_fold` re-verifies before `os.rename`.
- **N6-2: CLOSED** (`src/subagent/staging.py:478-483,880-884,898-934`) — `_stage_write` opens `item.source` (`L478`) before `_open_parent(..., create=True)` (`L480`); `undo_rename` restores `old_rel` on `OSError`/`BaseException` when `renamed and not committed`.
- **N6-3: PARTIALLY CLOSED** (`src/subagent/staging.py:470-471,791-806,857,872,875`) — `_refusal_reason` now keeps `str(exc)` (closed); cross-case new-write dir-vs-file pair (`A/b.py` + `a`) still relies on apply-time refusal rather than C1 (non-blocking, no harm).
- **N6-4: CLOSED** (`src/subagent/staging.py:937-939`) — committed fold rename appends `old_rel` to `report.applied` alongside `rel`.

## 2. Restore-Path Harm Audit
- **Restore clobbering something:** **Safe** — `undo_rename` delegates to `_rename_fold(root_fd, new_parts, old_parts)` (`L882`), which opens both parents with `O_NOFOLLOW | O_DIRECTORY`, refuses dirs/symlinks (`L546-549`), and raises `EEXIST` if `old_parts` already holds a different `(st_dev, st_ino)` (`L558-564`), returning `False` (`L883-884`) without overwriting anything.
- **Restore across directories:** **Safe (minor empty dir, N7-3)** — `copy_out` never removes directories, so `old_parts`'s parent (e.g. `dst/A` in `A/foo.py` -> `a/foo.py`) still exists; `undo_rename` moves the file back to `dst/A/foo.py` intact, leaving only the empty newly created `dst/a/` dir.
- **`BaseException` during restore:** **No data harm (minor `.tmp` leak, N7-1)** — `undo_rename` catches only `OSError` (`L883`), so a `BaseException` inside `undo_rename` (`L915` or `L928`) bypasses `os.unlink(temp_name)` (`L920`/`L933`), leaking one `.tmp` file (tolerated by r6 spec); all FDs close via `finally:` (`L572-575,935-936,940-941`) and file content remains intact.

## 3. Findings

| ID | Sev | File:Line | Issue | Repro | Fix |
|---|---|---|---|---|---|
| N7-1 | non-blocking | `src/subagent/staging.py:880-884,912-920,925-933` | `os.unlink(temp_name)` runs after `undo_rename` outside a `finally:`; a `BaseException` during `undo_rename` leaks `temp_name` in `dst`. | Inject `OSError` on `os.replace` (`L903`) and `KeyboardInterrupt` on the 2nd `os.rename` (`L565` inside `undo_rename`): `.<pid>.<hex>.tmp` remains in `dst`. | Unlink `temp_name` *before* calling `undo_rename` (or wrap `undo_rename` in `try ... finally: os.unlink(temp_name)`). |
| N7-2 | non-blocking | `src/subagent/staging.py:874-878,917-921,930-931` | When `os.replace` raises `OSError` and `undo_rename` returns `False`, `L918` appends `old_rel` to `report.applied`, then `L921` (`refuse_write`) also puts `old_rel` in `report.refused`. (`L930-931` before `raise` is also dead code.) | Inject `OSError` on `os.replace` (`L903`) and on the 2nd `os.rename` (`L565`): `old_rel` appears in both `report.applied` and `report.refused`. | In `refuse_write`, skip setting `report.refused[old_rel]` if `old_rel` was already recorded in `report.applied` (and drop dead `L930-931`). |
| N7-3 | non-blocking | `src/subagent/staging.py:480,834,865` | Cross-dir CS fold failure leaves empty created `dst/a/` dir from `L480`; `early` is built at `L834` before `refused_probe` filters `deletes` at `L865` (currently safe via `L778,782`, leaving `L865` dead). | CS FS `A/foo.py` -> `a/foo.py` with `OSError` on `os.replace`: `dst/A/foo.py` restored, empty `dst/a/` remains. | Compute `early` after `L865` (matching r6); optionally `rmdir` newly created empty dirs on rollback. |
