# CI-1 r3: restore_protected keeps only the exact volume-root lost+found directory

Follows `REVIEW-CI1-R2-neon.md` (MEDIUM, `src/subagent/vm.py` `_protected_volume_paths`).
In 1512e96, `restore_protected` skips every tar member whose root component folds to
`lost+found`. A worker can plant `/workspace/lost+found/conftest.py` or
`/workspace/LOST+FOUND/test_x.py`, and it survives a recursive protected glob into
verification, where pytest collects it. The same skip also bypasses the non-directory
ancestor check for a protected host baseline file under such a root, so a worker symlink
in place of `lost+found` is written through (or a file in its place makes the extract fail).

`tests/ci1/SPEC.md`, `tests/ci1_r2/SPEC.md` (copy_out items 1, 2 and 4 unchanged) and
`tests/ci1_r2b/SPEC.md` still hold, except that the restore_protected rule of r2 item 3 is
narrowed as below (see `TCR.md`).

## Required behaviour (restore_protected)

The **only** entry restore_protected must never remove is the exact lowercase volume-root
`lost+found` when it is a directory (`parts == ("lost+found",)` and a directory member).
Everything else is an ordinary path, matched against the protected patterns and the
ancestor rule like any other:

1. Protected-matching worker files below the exact `lost+found` (`lost+found/conftest.py`,
   `lost+found/sub/test_bypass.py`) are removed before verification, with recursive globs
   (`**/conftest.py`, `**/test_*.py`) and with `**`. The `lost+found` directory itself stays.
2. A case-variant root (`LOST+FOUND`, `Lost+Found`) and anything below it is ordinary:
   protected-matching files below it are removed, and under `**` the root itself is removed.
3. A non-directory root `lost+found` (file or symlink, any case) that matches a protected
   pattern is removed.
4. Host baseline protected files under a `lost+found`-folding root (`lost+found/test_host.py`,
   `LOST+FOUND/test_host.py`) are staged by `_stage_protected` and restored with the host's
   bytes; extra protected-matching worker files beside them are removed. If the worker
   replaced that root with a symlink or a regular file, the ancestor rule removes it first:
   afterwards the root is a real directory holding the host's file, and nothing was written
   through the link (`src/test_host.py` does not exist).

In every case the locked test file `tests/test_a.py` is restored to the host's bytes.

## How it is tested

Through the locked `tests/ci1_r2` fixtures (the r2 wrapper over the `tests/ci1` fake; helper
commands run for real, sandboxed, on the volume directory). The macOS volume directory is
case-insensitive, so each test uses one spelling at a time. The tests check the volume after
`restore_protected` returns, which is what verification then reads.

All 16 fail on 1512e96. A candidate with Neon's one-line narrowing
(`if not parts or (parts == ("lost+found",) and member.isdir()): continue`) passes them.
