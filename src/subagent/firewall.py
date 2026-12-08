"""Read-only check of the macOS Application Firewall for the running interpreter.

The host bridge proxy runs inside this process, so a firewall rule that blocks incoming
connections to the interpreter makes every worker connection die. Only query flags are used.
"""

from __future__ import annotations

import os
import re
import subprocess
import sys
from collections.abc import Callable
from typing import Any

SOCKETFILTERFW = "/usr/libexec/ApplicationFirewall/socketfilterfw"


def run_socketfilterfw(argv: list[str]) -> tuple[int, str]:
    """Run socketfilterfw with a read-only query; raises OSError when the tool is missing."""
    done = subprocess.run(argv, capture_output=True, text=True, timeout=10, check=False)
    return done.returncode, done.stdout


def app_firewall_status(
    executable: str | None = None,
    *,
    runner: Callable[[list[str]], tuple[int, str]] | None = None,
    platform: str | None = None,
) -> dict[str, Any]:
    exe = os.path.realpath(executable if executable is not None else sys.executable)
    row: dict[str, Any] = {
        "state": "not_applicable",
        "executable": exe,
        "warning": None,
        "unblock_command": None,
    }
    if (sys.platform if platform is None else platform) != "darwin":
        return row
    run = runner if runner is not None else run_socketfilterfw
    row["state"] = "unknown"
    try:
        code, out = run([SOCKETFILTERFW, "--getglobalstate"])
        match = re.search(r"State\s*=\s*(\d)", out or "")
        if code != 0 or match is None:
            return row
        state = int(match.group(1))
        if state == 0:
            row["state"] = "off"
            return row
        if state == 2:
            blocked = True
        else:
            code, out = run([SOCKETFILTERFW, "--getappblocked", exe])
            text = (out or "").strip()
            if code != 0:
                return row
            if text.endswith("is blocked."):
                blocked = True
            elif text.endswith("is permitted."):
                blocked = False
            else:
                return row
    except (OSError, subprocess.SubprocessError):
        return row
    if not blocked:
        row["state"] = "allowed"
        return row
    command = f"sudo {SOCKETFILTERFW} --unblockapp {exe}"
    row["state"] = "blocked"
    row["unblock_command"] = command
    row["warning"] = (
        f"warning: the macOS Application Firewall blocks incoming connections to {exe}, "
        f"so the host bridge cannot be reached from a worker VM; to allow it run: {command}"
    )
    return row
