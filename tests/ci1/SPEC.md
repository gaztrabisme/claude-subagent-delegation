# CI-1: copy_in tolerates the volume-root lost+found; it never reaches the worktree

Defect (live, Apple `container` 1.7.1, 2026-12-08,
`wiki/status/finish-line/evidence/check3-real-task-2026-12-08.md`): a fresh slot volume is
ext4 and holds a root-owned `lost+found` at its root. `AppleContainerBackend.copy_in` empties
the volume with `find /workspace -mindepth 1 -delete` in the helper (uid 1000), which fails
with `find: '/workspace/lost+found': Permission denied`, so `copy_in` raises `copy_in_failed`
and no worker can start. The same directory also breaks `chown -R ... /workspace` and
`tar -cf - -C /workspace .` (GNU tar exits 2 on an unreadable directory), so `copy_out` and
`restore_protected` would fail next.

In this file, "the volume-root lost+found" means exactly `/workspace/lost+found`. A
`lost+found` anywhere else (`/workspace/sub/lost+found`, `lost+found.old`, `xlost+found`)
is an ordinary path.

## Required behaviour

1. **copy_in succeeds past it.** On a volume whose root holds a root-owned, unreadable,
   undeletable `lost+found`, `copy_in` returns the manifest, sets `vm.baseline`, and the
   volume then holds exactly the worktree's files (outside the volume-root `lost+found`).
   Everything else that was in the volume before is removed first: files, dot files,
   directories, symlinks, nested `lost+found` directories and names that only resemble it
   (`lost+found.bak`, `lost+found2`, `xlost+found`). A second `copy_in` on the same slot
   drops the first run's worker files. Removing the volume-root `lost+found` itself (for
   example by wiping as root) is allowed, not required.
2. **It never reaches the worktree.** `copy_out` succeeds with the root-owned
   `lost+found` present. It does not copy it (or anything below it) into the worktree, and
   it is not a worker change: an untouched volume gives `applied == []` and
   `refused == {}`, whatever `allowed_write_paths` says (including `**` and
   `lost+found/**`). A worker edit elsewhere is applied as before. A `lost+found` below the
   volume root (`src/lost+found/kept.py`) is an ordinary path and is copied out normally.
   `restore_protected` also succeeds with it present.
3. **Every other wipe failure fails closed.** If anything other than the volume-root
   `lost+found` cannot be removed, `copy_in` raises `IsolationError` with reason
   `copy_in_failed` and leaves `vm.baseline` unset, also when the volume-root `lost+found`
   is present in the same wipe. A root-owned `lost+found` below the root, or one with a
   look-alike name, is either wiped (it no longer exists after a successful `copy_in`) or
   makes `copy_in` raise `copy_in_failed`; it is never silently kept.
4. **Worker files inside the volume-root lost+found.** If the volume-root `lost+found` is
   readable and holds files (a worker wrote there), none of them is copied out or applied,
   even under `allowed_write_paths = ["**"]` or `["lost+found/**", ...]`; the worktree gets
   no `lost+found`. They are reported: `CopyOutReport.refused` holds `lost+found` or a key
   below it (any reason text), and no refusal for any other path is added. The worker's
   other changes are still applied.

Out of scope: a host worktree that itself contains a root `lost+found`; whether the real
volume root `/workspace` is writable by uid 1000 (the live `cannot delete ... Permission
denied` on `rmdir` suggests the volume root may be root-owned; the live check confirms).

## How the tests model the volume (offline)

`fakes/ci1_container.py` is the shared `tests/fakes/fake_container` (not modified) with two
changes:

- `volume create` also makes `<volume>/lost+found`, locked **rootowned**.
- `exec` runs the command for real on the host: `/workspace` in the argv is rewritten to the
  volume directory (and back in stdout/stderr), the working directory is the volume, the
  environment is PATH only, and `tar`, `find`, `chown` are GNU-behaving stand-ins from
  `fakes/ci1_tools.py` (the worker image is Debian). Other programs (`sh`, `rm`, ...) are
  the host's. The command runs under `sandbox-exec`: no write outside the volume (and
  `/dev`) is possible; a **rootowned** path cannot be listed, removed, chmod-ed or chown-ed
  unless the exec runs as root (`-u 0`, `-u root`, `--user 0:...`, `--uid 0`); an
  **immutable** path cannot be written or removed even by root.

The supported tar/find/chown options are listed in `fakes/ci1_tools.py`; anything else exits
64 with a `fake:` message. The fake answers EPERM where Linux answers EACCES and prints GNU's
`Permission denied` wording. The host file system is case-insensitive, so case variants of
`lost+found` are not tested.

The first five tests check the fake itself (they pass on any product code). The tests for
items 1, 2 and 4 fail on the current code with the live message; the fail-closed tests for
item 3 pass on it.
