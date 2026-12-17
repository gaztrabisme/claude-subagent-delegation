#!/usr/bin/env python3
"""Live check that the worker Seatbelt profile denies mounting (SV-96).

    uv run python scripts/smoke_sandbox_mount.py

Builds the real worker profile, then under sandbox-exec runs
`mount -t devfs devfs <scratch>` on a fresh empty folder under a temp dir this
script creates (no other path is ever mounted over). Prints MOUNT DENIED or
MOUNT SUCCEEDED. A mount that succeeded is unmounted at once, and the devfs
mount count (`mount | grep -c devfs`) must be back to its starting value.
Exit 0: denied and count unchanged. Exit 1: mount succeeded (profile gap) or
count not restored. Exit 2: the probe could not run.
"""

from __future__ import annotations

import os
import subprocess
import sys
import tempfile
from pathlib import Path

from subagent import sandbox


def devfs_count() -> int:
    out = subprocess.run(["mount"], capture_output=True, text=True, check=True).stdout
    return sum(1 for line in out.splitlines() if "devfs" in line)


def main() -> int:
    if sys.platform != "darwin":
        print("needs macOS sandbox-exec", file=sys.stderr)
        return 2
    root = Path(tempfile.mkdtemp(prefix="smoke-mount-")).resolve()
    scratch = root / "target"
    scratch.mkdir()
    before = devfs_count()
    mounted = False
    try:
        profile = sandbox.build_profile(
            [], [str(root)], write_allow_devices=True, deny_ipc_escapes=True,
        )
        proc = subprocess.run(
            [sandbox.SANDBOX_EXEC, "-p", profile,
             "/sbin/mount", "-t", "devfs", "devfs", str(scratch)],
            capture_output=True, text=True, timeout=30,
        )
        mounted = devfs_count() > before
        print(f"mount exit={proc.returncode} stderr={proc.stderr.strip()!r}")
        print("MOUNT SUCCEEDED" if mounted else "MOUNT DENIED")
    finally:
        if mounted:
            r = subprocess.run(["/sbin/umount", str(scratch)], capture_output=True, text=True)
            print(f"umount exit={r.returncode} {r.stderr.strip()!r}")
        after = devfs_count()
        # Remove only the two empty folders this script made (never recursive).
        for folder in (scratch, root):
            try:
                os.rmdir(folder)
            except OSError as exc:
                print(f"left {folder}: {exc}", file=sys.stderr)
    print(f"devfs mounts before={before} after={after}")
    if after != before:
        print("CLEANUP FAILED: devfs count not restored", file=sys.stderr)
        return 1
    return 1 if mounted else 0


if __name__ == "__main__":
    raise SystemExit(main())
