# Security Re-Review (Round 3): P1a staging, transactional fold groups, reviewer: Claude (Sonnet 5.5)

Scope: `git diff 081dcff 7a30d3e -- src/subagent/staging.py` (merged at bd75d8c): fold groups applied as temp write, move old spellings aside, rename, remove backups, roll back on failure; directories moved aside on dir-to-file swaps; `_remove_tree_at`; `name_max` check. Probes: /private/tmp/claude-501/p1a-probe-r5/r.py (APFS).

## Verdict: REVISE (2 blocking)

The rename/collision transaction works: refused paired writes keep the old file (probes F, G, I), no temp or backup is left after a refusal or an injected failure, names are random and fd-relative (no escape, no symlink followed on roll-back, planted names in `staged` are only ordinary files, probe E). But the new directory-swap code deletes whole directories outside the allowed paths, and an interrupt mid-transaction deletes the original.

## Findings

| ID | Sev | Where | What goes wrong | Repro | Fix |
|---|---|---|---|---|---|
| R3-1 | blocking | staging.py `_commit_write` (dir branch) + `_remove_tree_at`, called from the write loop | A write whose target is an existing `dst` directory renames the whole directory aside and then removes it recursively. Nothing checks that its contents are pending, allowed deletions. Result: files that `allowed_write_paths` forbids deleting, files the worker never saw (all-excluded dirs such as `config/.env`, `credentials.json`), and files the host added after `copy_in` are destroyed by one allowed write of a file with the directory's name. The deletes are reported as refused while the files are gone. Before this diff the same write failed with "Is a directory". | probe A: baseline `src/pkg/{a,b}.py`, worker replaces dir `src/pkg` with a file, `allowed=["src/*"]`: report refuses `a.py`/`b.py`, `dst` ends `src/pkg:file`, both files gone. Probe B: `dst/config/.env` + `credentials.json` (excluded, not in staging), worker creates file `config`, `allowed=["**"]`: applied `['config']`, `.env` destroyed. Probe C: host-added `newdir/host.txt` destroyed the same way. | Displace a directory only if every entry under it is a pending delete of this run (delete those files, then `rmdir` the now-empty dirs); otherwise refuse the write. Never `_remove_tree_at` a directory holding anything not in `deleted`. |
| R3-2 | blocking | staging.py write loop `finally` (the `elif backups:` branch) | The cleanup decides success by `failed is None`. A `BaseException` between `_move_aside` and `_commit_write` (KeyboardInterrupt, SystemExit, an injected crash) leaves `failed` as `None`, so the `finally` takes the success path: it deletes the moved-aside originals and closes fds. The original file is gone, the new one was never committed, only a `.tmp` remains, and the exception reports nothing about it. | probe H: case rename `foo.py` -> `Foo.py`, `_commit_write` raises a `BaseException` subclass: `dst` ends with only `.<pid>.<hex>.tmp` (the content), no `foo.py`, no `Foo.py`. | Track success with a flag set only after `_commit_write` returns; in `finally` put the backups back unless that flag is true. |
| R3-3 | non-blocking | `_stage_write` / `_move_aside` | On SIGKILL or power loss mid-transaction, `dst` keeps `.<pid>.<hex>.tmp`, `.old` or `.bak` hidden files and the original may be missing. Acceptable for a crash, but nothing cleans or reports them, and a later `copy_in` of `dst` would stage them as ordinary files. | probe H (shows the leftover). | Document, or log the backup names before the rename so a recovery tool can find them. |
| R3-4 | non-blocking | write loop, backup removal under `suppress(OSError)` | If removing a backup fails (EACCES, EBUSY) the backup stays in `dst` and the write is still reported applied, with nothing refused or logged. | by inspection. | Report leftover backup names in `refused` or a new list. |
| R3-5 | non-blocking | `_move_aside` (`_open_parent(create=False)` outside the `try`) | A missing parent for a paired delete raises `FileNotFoundError`, which fails the whole write instead of treating the delete as a no-op. False refusal only. | by inspection. | Treat `FileNotFoundError` from `_open_parent` as "nothing to move aside". |
| R3-6 | non-blocking | `_stage_write` | Parent directories are created before the temp write; a later failure leaves empty directories in `dst` (carry-over from round 1). | by inspection. | Remove empty dirs this run created on failure. |
| R3-7 | non-blocking | carry-over | C2-C11 (mode-only changes, empty dirs, config-file set, hard-link leak, secret patterns, etc.) unchanged by this diff. | n/a | n/a |

## Probes (APFS, case-insensitive)

| Probe | Result |
|---|---|
| A dir -> file, `allowed=["src/*"]` | files under the dir destroyed although their deletes were refused (R3-1). |
| B new file over a `dst` dir holding excluded `.env` + `credentials.json` | directory and secrets destroyed (R3-1). |
| C new file over a host-added directory | directory destroyed (R3-1). |
| D refused modify + new nested file | no leftover hidden files in `dst`. OK. |
| E staged files named `.1.deadbeef.{tmp,old,bak}` | copied as ordinary files, no interference (names random per run, 64 bits). OK. |
| F `os.replace` failing with injected ENOSPC | `dst` keeps `foo.py:orig`, no hidden leftovers, both paths refused. OK. |
| G `dst/foo.py` is a symlink, case rename | refused; the symlink is neither followed nor replaced. OK. |
| H `BaseException` in `_commit_write` | original deleted, only a `.tmp` remains (R3-2). |
| I two fold groups, second refused by glob | first applied, second keeps `b.py`. OK. |
| J 230-byte case rename; J2 254-byte new file | both applied (short temp names). OK. |
| K file -> dir; L dir -> file with every delete allowed | applied correctly. OK. |

## Other checks

- Backup and temp names: `.<pid>.<16 hex>.<ext>` in the target's own directory, fd-relative; no `/`, cannot escape `dst`; a collision needs a 64-bit guess.
- Roll-back: `os.rename` on directory fds by name, so a symlink is never followed (probe G).
- Ordering between groups: `early` deletes run first, then writes in sorted order, each with only its own fold-equal deferred deletes; probe I confirms independence.

## Test change request notes (no edits made)

Pin both blocking items in a fresh folder: (1) dir-to-file swap and new-file-over-directory where the directory holds anything not in the pending deletes (allowed-glob case, excluded-only directory, host-added file) must leave the directory untouched and refuse the write; (2) a `BaseException` injected between move-aside and commit (monkeypatch the commit step) must leave the original in `dst`.
