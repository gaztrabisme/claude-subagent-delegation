# Security Re-Review (Round 5): P1a staging, N6-1 fix, reviewer: Claude (Sonnet 5.5)

Scope: `git diff 2ffd852 035a16e -- src/subagent/staging.py` (tip afa7c61): `_stat_target`, the EEXIST check in `_rename_fold`, the planning refusal for distinct-inode pairs, `undo_rename` (restore new -> old on a failed replace), the paired delete reported applied, source opened before parent creation. Probes: /private/tmp/claude-501/p1a-probe-r5/ (`r6.py` new; `r.py`, `r3.py`, `r4.py` re-run), APFS case-insensitive plus a case-sensitive APFS image as `dst`.

## Verdict: APPROVE (0 blocking)

N6-1 is closed: a rename or write never replaces a different existing file at the new spelling, on a case-sensitive `dst` or with a host-added file there. The restore path never overwrites anything that appeared at the old name, and no probe produced data loss, an escape, or a symlink follow. What remains is reporting accuracy, one leftover `.tmp` under a double interrupt, and host-side races outside the S198 bar.

## Findings

| ID | Sev | Where | What goes wrong | Repro | Fix |
|---|---|---|---|---|---|
| R5-1 | non-blocking | write loop, `except OSError` branch | When the restore cannot run (a distinct file appeared at the old name) the code appends the old path to `applied`, then `refuse_write` also puts the same path in `refused`. The report lists `foo.py` as both applied and refused. `dst` itself is safe (the host file is kept, the renamed file keeps its old content). | probe 1: `dst` = `Foo.py:orig`, `foo.py:HOSTNEW`; applied `['foo.py']`, refused includes `foo.py`. | Drop the paired old path from `refused` when it was appended to `applied`, or report neither and name the new spelling. |
| R5-2 | non-blocking | write loop, `except BaseException` branch | `undo_rename` catches only `OSError`. A second `BaseException` raised during the restore skips the `os.unlink(temp_name)`, so the `.tmp` is left in `dst` (the file itself stays at the new spelling with the old content; nothing lost). | probe 3: `Crash` in replace, then `Crash` in the restore rename: `dst` = `Foo.py:orig` plus `.<pid>.<hex>.tmp`. | Put the temp unlink in a `finally` that runs before the restore. |
| R5-3 | non-blocking | planning loop | A case-sensitive `dst` that really holds `foo.py` and `Foo.py` can no longer take "delete `foo.py` and edit `Foo.py`" in one run: it is refused whole ("fold group would replace a different existing file"), and `foo.py` is held. Fail-closed, reported, no loss. | probe 5 (and E): both files intact, refused. | Acceptable; or apply the delete and the edit independently when the two entries are distinct inodes. |
| R5-4 | non-blocking | `early` computed before the held filter | `early` is built from `deletes` before `refused_probe`/`held` is applied, so a held delete that is not in `paired_old` would still run through `early`. I could not reach this state (prefix cases are refused earlier in the loop, fold cases are paired), so it is latent. | by inspection. | Recompute `early` from the filtered `deletes`. |
| R5-5 | non-blocking | `_rename_fold` check then `os.rename` | Host-side race (third party writing in `dst`, not the worker, outside the bar): a distinct file created at the new name between the inode check and the rename is overwritten. | probe 4: host `Foo.py` ("HOSTRACE") replaced. | Use an exclusive rename (`renamex_np` with `RENAME_EXCL` on macOS, `renameat2` with `RENAME_NOREPLACE` on Linux) or `link` then `unlink`. |
| R5-6 | non-blocking | carry-over | R4-3 (type swaps always refused), R4-4-style overwrite of host-added files by plain creates, R4-6 (stale `.tmp` after SIGKILL), C2-C11. | n/a | n/a |

## Probes

| Probe | Result |
|---|---|
| 1 host file appears at the old name before the restore (injected ENOSPC on replace) | restore refused, host file kept, renamed file keeps old content, no leftover. Report contradiction (R5-1). |
| 2 cross-directory restore (`a/foo.py` -> `A/foo.py` on a case-sensitive `dst`, replace fails) | `a/foo.py:orig` restored, `A/` left empty, no leftover. 2b success: `A/foo.py:new`. |
| 3 `BaseException` in replace, then in the restore | no data lost; one `.tmp` left (R5-2). |
| 4 distinct file appears at the new name between check and rename | overwritten (R5-5, out of scope). |
| 5 case-sensitive `dst` with both `foo.py` and `Foo.py`; host-added `Foo.py` | whole group refused, both originals kept (R5-3). |
| 6 ordinary case rename on APFS; 6b with a failing replace | applied (both paths listed); on failure `foo.py:orig` is restored, no leftover. |
| earlier r.py probes A, B, C | directory targets refused, files and secrets intact. D, E, F, G unchanged and clean. |
| earlier r4/r3 probes (file -> dir, dir -> file, long names, delete both + create `FOO.py`) | unchanged, fail-closed. |

## Other checks

- The EEXIST check compares `(st_dev, st_ino)`, so on APFS (alias of the same inode) the rename proceeds; on a case-sensitive `dst` a distinct file is never replaced.
- The restore calls `_rename_fold(new -> old)`, which repeats the directory, symlink and inode checks, so it cannot clobber or follow a symlink; failures return `False` without raising.
- Opening the source before `_open_parent(create=True)` means a missing or unreadable staged source no longer creates empty parent directories.
- Names: temp names stay `.<pid>.<16 hex>`, `O_EXCL|O_NOFOLLOW`, fd-relative.
