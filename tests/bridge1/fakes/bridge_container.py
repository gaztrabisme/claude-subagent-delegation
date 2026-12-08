#!/usr/bin/env python3
"""BRIDGE-1 fake `container`: the shared fake (tests/fakes/fake_container) plus a real HTTP probe.

Every call is handed to the shared fake unchanged, except a canary run whose command carries
`--http HOST:PORT`. For that run the REAL images/subagent-canary is executed on the host with
`--allow L --http L --timeout T`, where L is scenario `bridge_listen` (a 127.0.0.1 listener the
test controls) and T is scenario `bridge_timeout` (default 1.0). Its failure lines are merged
into the shared fake's canary output: a failing probe removes `CANARY_OK`, adds the probe's own
lines and makes the run exit 1. Every probe is appended to bridge_probe.jsonl in the state dir.
Offline: the probe only dials the loopback listener.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve()
REPO = HERE.parents[3]
SHARED = REPO / "tests" / "fakes" / "fake_container"
CANARY = REPO / "images" / "subagent-canary"


def http_targets(argv: list[str]) -> list[str] | None:
    if not argv or argv[0] != "run":
        return None
    for index, token in enumerate(argv):
        if os.path.basename(token) == "subagent-canary":
            command = argv[index + 1:]
            return [command[i + 1] for i, tok in enumerate(command)
                    if tok == "--http" and i + 1 < len(command)]
    return None


def main() -> None:
    argv = [a for a in sys.argv[1:] if a != "--debug"]
    targets = http_targets(argv)
    if not targets:
        os.execv(sys.executable, [sys.executable, str(SHARED), *sys.argv[1:]])
    state = Path(os.environ["FAKE_CONTAINER_STATE"])
    path = state / "scenario.json"
    scenario = json.loads(path.read_text()) if path.exists() else {}
    listen = scenario.get("bridge_listen")
    if not listen:
        sys.stderr.write("fake: scenario bridge_listen is not set\n")
        sys.exit(3)
    probe = subprocess.run(
        [sys.executable, str(CANARY), "--allow", listen, "--http", listen,
         "--timeout", str(scenario.get("bridge_timeout", 1.0))],
        capture_output=True, env={"PATH": "/usr/bin:/bin"}, timeout=60,
    )
    probe_lines = [ln.strip() for ln in probe.stdout.decode(errors="replace").splitlines()
                   if ln.strip()]
    with open(state / "bridge_probe.jsonl", "a") as log:
        log.write(json.dumps({"targets": targets, "listen": listen,
                              "exit": probe.returncode, "lines": probe_lines,
                              "stderr": probe.stderr.decode(errors="replace")}) + "\n")
    shared = subprocess.run([sys.executable, str(SHARED), *sys.argv[1:]],
                            capture_output=True, stdin=subprocess.DEVNULL)
    lines = [ln for ln in shared.stdout.decode(errors="replace").splitlines() if ln.strip()]
    code = shared.returncode
    if probe.returncode != 0:
        # The real canary reports the listener under its mapped address; report the target the
        # backend asked for, as the real canary inside the slot would.
        mapped = []
        for line in probe_lines:
            if line == "CANARY_OK":
                continue
            mapped.append(line.replace(listen, targets[0]))
        lines = [ln for ln in lines if ln.strip() != "CANARY_OK"] + mapped
        code = code or 1
    sys.stdout.write("".join(ln + "\n" for ln in lines))
    sys.stderr.write(shared.stderr.decode(errors="replace"))
    sys.exit(code)


if __name__ == "__main__":
    main()
