# Security Re-Review (Round 6): P1a-fix, no-replace new-file writes, reviewer: Claude (Sonnet 5.5)

Scope: `git diff 035a16e fc3f2f7 -- src/subagent/staging.py` (tip 6087820): new-file writes use `os.link(temp, target, dir fds, follow_symlinks=False)` then unlink the temp (EEXIST refused); baseline edits and fold renames keep `os.replace`; `_sweep_stale_temps` with `^\.\d+\.[0-9a-f]{16}\.tmp$` before writing. Probes: /private/tmp/claude-501/p1a-probe-r5/r7.py (APFS, plus a real exFAT image as a no-hard-link `dst`).

## Verdict: APPROVE (0 blocking)

The new-file race is closed: a file, a directory entry or a dangling symlink that appears at the target in the window is never replaced or followed. The change adds no way to write, delete or read outside the allowed paths. What stays open is the baseline-edit overwrite (`os.replace`), which is a larger window than the one fixed here (see the RR-P1a-1 section).

## Findings

| ID | Sev | Where | What goes wrong | Repro | Fix |
|---|---|---|---|---|---|
| R6-1 | non-blocking | new-file branch (`os.link`) | On a `dst` volume without hard links every new file is refused ("Operation not supported"); edits to existing files still land. Fail-closed and reported, but P1a cannot add files there (exFAT, some network and FUSE volumes). | probe d: exFAT image, new `new.py` refused, edited `keep.txt` applied. | On ENOTSUP/EPERM/EMLINK fall back to `open(O_CREAT|O_EXCL|O_NOFOLLOW)` on the target plus a fd copy (still no-replace), or state the requirement. |
| R6-2 | non-blocking | new-file branch, `suppress(OSError)` on the temp unlink | If the unlink fails after a successful link, the temp stays as a second hard link to the new file (nlink 2) and the write is reported applied with no signal. It is removed by the next run's sweep, but only in a directory where a later write lands. | probe e: injected unlink failure, `new.py` and `.<pid>.<hex>.tmp` both present, nlink 2; a second run clears it. | Report the leftover name in a list, or retry the unlink; low impact (same content, host owns it). |
| R6-3 | non-blocking | `_sweep_stale_temps` | The pattern matches by name only. A user file or symlink with exactly that shape in a directory where a write lands is deleted silently (the symlink itself, never its target). A concurrent `copy_out` running for the same `dst` directory has its live temp removed, so that write is refused (ENOENT), not lost. Look-alikes (`.env.tmp`, short hex, a directory of that name, a match in a directory without a write) are untouched. | probe f: `.1.0123456789abcdef.tmp` file and `.2.…tmp` symlink removed, outside target intact; `.env.tmp`, `.123.abc.tmp`, the directory and `other/.4…tmp` kept. | Sweep only when the pid in the name is not alive (`os.kill(pid, 0)`), or older than the run. |
| R6-4 | non-blocking | `os.replace` paths | See the RR-P1a-1 section: baseline edits and fold renames still overwrite whatever is at the target. | probes c, c2. | A dst hash check before the replace. |
| R6-5 | non-blocking | `os.link(..., follow_symlinks=False)` | On a platform without `linkat` support Python raises `NotImplementedError` (not an `OSError`), which would abort `copy_out` instead of refusing. Supported on macOS and Linux (probes pass). | by inspection. | Catch `NotImplementedError` as a refusal. |
| R6-6 | non-blocking | carry-over | R4-3 (type swaps refused), R5-1 (path in both applied and refused when a restore is blocked), R5-2 (double interrupt leaves a `.tmp`), R5-3 (distinct case-pair edits refused as a group), R5-4, C2-C11. | n/a | n/a |

## Probes

| Probe | Result |
|---|---|
| a host file appears at a new target between check and link | `EEXIST`, refused, host file untouched, temp removed. Closed. |
| b the same inside a freshly created subdirectory | refused, host file untouched. Closed. |
| b2 host plants a dangling symlink at the target | refused; the symlink is not followed, the outside path is never created. Closed. |
| c host replaces a baseline file in the `os.replace` window | worker content overwrites the host content (R6-4). |
| c2 host edits a baseline file during the worker run | worker content overwrites it; there is no drift check (R6-4). |
| d exFAT `dst` | new file refused with a clear reason, edit applied (R6-1). |
| e temp unlink fails after link | second hard link left, swept by the next run (R6-2). |
| f sweep targets | exact-pattern lookalike file and symlink removed, everything else kept (R6-3). |

## RR-P1a-1: can it be closed?

- The race on new files (and in new subdirectories) is closed by an atomic no-replace link: probes a, b, b2. That part of RR-P1a-1 can be closed.
- Not closed: files that already exist in the baseline (edits and fold renames) still go through `os.replace`, so a host change at the target is overwritten. The race window is microseconds, but the exposure is the whole copy-in to copy-out span, because `copy_out` never compares `dst` with the baseline (probe c2: a host edit made during the worker run is lost without a trace). Under the delegation design (the package owns its worktree, nobody edits `dst` while the worker runs) this does not occur, so the bound is: loss of an uncommitted host edit to a file the worker also changed, only if someone edits the package worktree during a run.
- To shrink it: add a `dst`-hash-against-baseline check immediately before each `os.replace` (open with `O_NOFOLLOW`, hash, refuse on mismatch). The remaining bound is then a host write in the microseconds between the hash and the replace. An exclusive swap-and-verify (`renamex_np` with `RENAME_SWAP`) would close that too but is not portable.
- Recommendation for the residual register: close the new-file part now; keep a bounded entry for the baseline overwrite (owner: P1a, fix: the drift check, expiry at the next review) unless the drift check is built in this wave.
