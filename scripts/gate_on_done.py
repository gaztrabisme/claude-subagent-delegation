#!/usr/bin/env python3
"""Run a gate command on the host after a subagent run has ended.

Usage: gate_on_done.py --run RUN_ID --gate CMD [--expect REGEX]
                       [--sessions-dir DIR] [--timeout S]

Waits (poll every 15 s, bounded by --timeout, default 7200) for
<sessions-dir>/done/<RUN_ID>.json, then runs CMD (shlex.split, no shell,
fixed PATH) and writes <sessions-dir>/gates/<RUN_ID>.json.

Exit 0 on PASS, 1 on FAIL, 124 on timeout. Never prints environment values.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import shlex
import subprocess
import sys
import time
from datetime import UTC, datetime
from pathlib import Path

POLL_SECONDS = 15.0
GATE_TIMEOUT = 3600
BASE_PATH = "/usr/bin:/bin:/usr/sbin:/sbin"


def devfs_count() -> int:
    try:
        out = subprocess.run(
            ["/sbin/mount"], capture_output=True, text=True, timeout=30, check=False
        ).stdout
    except (OSError, subprocess.SubprocessError):
        return -1
    return sum(1 for line in out.splitlines() if "devfs" in line)


def run_gate(cmd: str) -> tuple[int, str]:
    env = {
        "PATH": BASE_PATH + ":" + os.path.dirname(sys.executable),
        "HOME": os.environ.get("HOME", ""),
    }
    try:
        proc = subprocess.run(
            shlex.split(cmd),
            capture_output=True,
            text=True,
            env=env,
            timeout=GATE_TIMEOUT,
            check=False,
        )
    except subprocess.TimeoutExpired:
        return 124, "gate timed out"
    except (OSError, ValueError) as exc:
        return 127, f"cannot run gate: {exc.__class__.__name__}"
    return proc.returncode, (proc.stdout or "") + (proc.stderr or "")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--run", required=True)
    ap.add_argument("--gate", required=True)
    ap.add_argument("--expect")
    ap.add_argument(
        "--sessions-dir", default=str(Path.home() / ".subagent-mcp" / "sessions")
    )
    ap.add_argument("--timeout", type=float, default=7200)
    ap.add_argument("--poll", type=float, default=POLL_SECONDS, help=argparse.SUPPRESS)
    args = ap.parse_args(argv)

    sessions = Path(args.sessions_dir)
    done = sessions / "done" / f"{args.run}.json"
    deadline = time.monotonic() + args.timeout
    while not done.exists():
        if time.monotonic() >= deadline:
            print(f"timeout waiting for {done}", file=sys.stderr)
            return 124
        time.sleep(max(0.0, min(args.poll, deadline - time.monotonic())))

    code, output = run_gate(args.gate)
    tail = output.splitlines()[-20:]
    count = devfs_count()
    record: dict = {
        "run_id": args.run,
        "gate": args.gate,
        "exit_code": code,
    }
    ok = code == 0
    # A pytest summary with any failure or error is a FAIL even when the
    # gate exits 0 (e.g. a `| tail -1` pipeline) or --expect also matches.
    failed = re.search(r"\b[1-9]\d* (failed|errors?)\b", output) is not None
    record["failures_seen"] = failed
    ok = ok and not failed
    if args.expect is not None:
        matched = re.search(args.expect, output, re.MULTILINE) is not None
        record["matched"] = matched
        ok = ok and matched
    record.update(
        tail=tail,
        devfs_count=count,
        verdict="PASS" if ok else "FAIL",
        finished_at=datetime.now(UTC).isoformat(),
    )
    out = sessions / "gates" / f"{args.run}.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(record, indent=2) + "\n")
    print(f"{record['verdict']} exit={code} devfs_count={count} -> {out}")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
