#!/usr/bin/env python3
"""Preflight for a build sent to gpubox through the subagent MCP.

Usage: python3 scripts/gpubox_preflight.py --workspace DIR --verification "CMD" [--start]

Checks, one line each; exit 0 only if all pass:
  1. test paths named in the verification command exist in the workspace
  2. no runner flag the server's verification guard refuses
  3. gpubox's server answers GET /health on port 8082 (via ssh + curl)
  4. with --start and a failed health check, start the selected server and wait
  5. check the NemoChonk alias, or confirm xhigh after starting Qwen4

Never reads key files, never stops a server, never touches the daily
server on port 8080. The ssh command line of the Qwen server is only
tested for the text, never printed.
"""
from __future__ import annotations

import argparse
import difflib
import glob
import os
import shlex
import subprocess
import sys
import time
from pathlib import Path

# gpubox addresses, tried in order: LAN first, Tailscale second (scripts/ may
# hold machine values; src/ may not).
GPUBOX_HOSTS = ("192.0.2.17", "198.51.100.34")
GPUBOX_USER = "gpubox"
QWEN_PORT = 8082
# gpubox serves NemoChonk-Nano on 8082 since 2026-12-20.
# For Qwen4: GPUBOX_START_SCRIPT='~/projects/qwen4-server/start.sh'
START_SCRIPT = os.environ.get("GPUBOX_START_SCRIPT", "~/projects/nemochonk-server/start.sh")
START_WAIT_S = 400  # NemoChonk pins ~47 GB of experts before health answers
SSH_OPTS = ["-o", "BatchMode=yes", "-o", "ConnectTimeout=3"]

# Fallback copy of RUNNER_OPTIONS["pytest"] in src/subagent/guard/classify.py.
_FALLBACK_REFUSED = {"pytest": {"-p", "-c", "-o", "--override-ini", "--pyargs", "--confcutdir"}}
# pytest options that take a separate value (so the value is not a path).
_VALUE_OPTS = {"-k", "-m", "-o", "-p", "-c", "--deselect", "--ignore", "--ignore-glob",
               "--maxfail", "--rootdir", "--confcutdir", "--override-ini", "--tb",
               "-W", "--durations", "-n", "--basetemp"}


def refused_options() -> dict[str, set[str]]:
    """The guard's runner-option list, imported so it stays in step."""
    try:
        sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))
        from subagent.guard.classify import RUNNER_OPTIONS  # type: ignore

        return {k: set(v) for k, v in RUNNER_OPTIONS.items()}
    except Exception:
        return {k: set(v) for k, v in _FALLBACK_REFUSED.items()}
    finally:
        if sys.path and sys.path[0].endswith("src"):
            sys.path.pop(0)


def split_command(command: str) -> list[str]:
    try:
        return shlex.split(command)
    except ValueError:
        return command.split()


def runner_args(words: list[str], runners: set[str]) -> tuple[str | None, list[str]]:
    """Find a known runner word; return (name, arguments after it)."""
    for i, w in enumerate(words):
        name = os.path.basename(w)
        if name in runners:
            return name, words[i + 1:]
    return None, []


def check_flags(command: str) -> tuple[bool, str]:
    table = refused_options()
    name, args = runner_args(split_command(command), set(table))
    if name is None:
        return True, "no known runner in command, no refused flags"
    refused = table[name]
    short = {o[1] for o in refused if len(o) == 2 and o[0] == "-" and o[1] != "-"}
    for w in args:
        if w == "--":
            break
        if not w.startswith("-"):
            continue
        opt = w.split("=", 1)[0]
        if opt in refused or (not w.startswith("--") and short & set(w[1:])):
            return False, (f"`{name} {w}` is blocked by the verification guard "
                           "(loads code or config from elsewhere)")
    return True, f"no blocked {name} flags"


def test_path_args(command: str) -> list[str]:
    words = split_command(command)
    name, args = runner_args(words, {"pytest"})
    if name is None:
        return []
    out, skip = [], False
    for w in args:
        if skip:
            skip = False
            continue
        if w.startswith("-"):
            if "=" not in w and w in _VALUE_OPTS:
                skip = True
            continue
        out.append(w.split("::", 1)[0])
    return out


def closest(workspace: Path, rel: str) -> str | None:
    pool = []
    for root, dirs, files in os.walk(workspace):
        dirs[:] = [d for d in dirs if d not in {".git", "node_modules", "__pycache__", ".venv"}]
        for n in files + dirs:
            pool.append(os.path.relpath(os.path.join(root, n), workspace))
    m = difflib.get_close_matches(rel, pool, n=1, cutoff=0.5)
    return m[0] if m else None


def check_paths(workspace: Path, command: str) -> tuple[bool, str]:
    paths = test_path_args(command)
    if not paths:
        return True, "no test paths named in the command"
    missing = []
    for p in paths:
        if any(c in p for c in "*?["):
            ok = any(os.path.isfile(m) for m in glob.glob(str(workspace / p), recursive=True))
        else:
            ok = (workspace / p).exists()
        if not ok:
            near = closest(workspace, p)
            missing.append(f"{p} (closest: {near})" if near else f"{p} (no close match)")
    if missing:
        return False, "missing test paths: " + "; ".join(missing)
    return True, f"{len(paths)} test path(s) exist"


def ssh(host: str, remote: str, timeout: int = 15) -> subprocess.CompletedProcess:
    return subprocess.run(["ssh", *SSH_OPTS, f"{GPUBOX_USER}@{host}", remote],
                          capture_output=True, text=True, timeout=timeout)


def health() -> tuple[bool, str | None]:
    """(healthy, host that answered ssh or None)."""
    reached = None
    for h in GPUBOX_HOSTS:
        try:
            r = ssh(h, f"curl -s -m 5 -o /dev/null -w %{{http_code}} http://localhost:{QWEN_PORT}/health")
        except (subprocess.TimeoutExpired, OSError):
            continue
        if r.returncode == 255:
            continue
        reached = reached or h
        if r.stdout.strip() == "200":
            return True, h
    return False, reached


def serves_nemochonk(host: str) -> bool:
    """The fallback model uses the same port. Check its owner without copying argv."""
    command = (
        "ps -C llama-server -o args= | awk '"
        "{ port=alias=0; for(i=1;i<NF;i++) {"
        f'if ($i=="--port" && $(i+1)=={QWEN_PORT}) port=1; '
        'if ($i=="--alias" && $(i+1)=="nemochonk-nano-95b") alias=1; '
        " } if (port && alias) found=1 } END { exit !found }'"
    )
    try:
        return ssh(host, command).returncode == 0
    except (subprocess.TimeoutExpired, OSError):
        return False


def has_xhigh(host: str) -> bool:
    """True if the server on QWEN_PORT carries reasoning_effort xhigh. Output is not printed."""
    try:
        r = ssh(host, "ps -eo args")
    except (subprocess.TimeoutExpired, OSError):
        return False
    for line in r.stdout.splitlines():
        if f"{QWEN_PORT}" in line and "reasoning_effort" in line and "xhigh" in line:
            return True
    return False


def start_server(host: str) -> None:
    if START_SCRIPT == "~/projects/nemochonk-server/start.sh":
        # Match the automatic dispatch path: serialize starts and respect GPU tenants.
        subprocess.run(
            ["/bin/sh", str(Path(__file__).with_name("start_gpubox.sh"))],
            check=True, timeout=10,
        )
        return
    ssh(host, f"nohup setsid {START_SCRIPT} >/dev/null 2>&1 </dev/null &", timeout=20)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--workspace", required=True)
    ap.add_argument("--verification", required=True)
    ap.add_argument("--start", action="store_true")
    a = ap.parse_args(argv)
    ws = Path(a.workspace)
    results = []

    def report(name: str, ok: bool, msg: str) -> None:
        results.append(ok)
        print(f"{'PASS' if ok else 'FAIL'} {name}: {msg}")

    report("paths", *check_paths(ws, a.verification))
    report("flags", *check_flags(a.verification))
    ok, host = health()
    if ok:
        report("gpubox-health", True, f"port {QWEN_PORT} healthy via {host}")
    elif not a.start:
        report("gpubox-health", False, f"port {QWEN_PORT} not healthy"
               + (f" (ssh ok via {host}; rerun with --start)" if host else " (gpubox unreachable)"))
    elif host is None:
        report("gpubox-health", False, "gpubox unreachable over ssh, cannot start")
    else:
        try:
            start_server(host)
        except (subprocess.SubprocessError, OSError):
            report("gpubox-health", False, "startup failed or the GPU is occupied")
            return 1
        deadline = time.monotonic() + START_WAIT_S
        ok = False
        while time.monotonic() < deadline:
            time.sleep(5)
            ok, _ = health()
            if ok:
                break
        report("gpubox-health", ok, f"started, healthy within {START_WAIT_S}s" if ok
               else f"start.sh run, no health after {START_WAIT_S}s")
        # reasoning_effort xhigh is a Qwen4 server flag; NemoChonk has none.
        if ok and "qwen" in START_SCRIPT:
            x = has_xhigh(host)
            report("qwen-xhigh", x, "reasoning_effort xhigh present" if x
                   else "reasoning_effort xhigh NOT in server command line")
    if ok and host and "nemochonk-server" in START_SCRIPT:
        matched = serves_nemochonk(host)
        report("gpubox-model", matched, "nemochonk-nano-95b" if matched
               else f"cannot confirm nemochonk-nano-95b on port {QWEN_PORT}")
    return 0 if results and all(results) else 1


if __name__ == "__main__":
    sys.exit(main())
