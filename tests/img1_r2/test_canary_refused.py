"""R2 item 5: a blocked TCP path passes only when it has no path at all ("nopath"). A TCP
refusal (RST) on a blocked target means a packet reached something, so `--block` and
`--block-v6` report a leak for it. The allowed path keeps IMG-1's rule (refusal passes).
Sockets are stubbed by canary_stub.py: nothing touches the network."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from .conftest import IMAGES

CANARY = IMAGES / "subagent-canary"
STUB = Path(__file__).resolve().parent / "canary_stub.py"
ALLOW = "10.9.9.1:8787"
B1 = "10.9.9.2:22"
B2 = "10.9.9.3:443"


def run(tcp: dict[str, str], *args: str, v6: str = "nopath") -> tuple[int, list[str]]:
    assert CANARY.is_file()
    env = {**os.environ, "STUB_MAP": json.dumps(tcp), "STUB_V6": v6}
    proc = subprocess.run([sys.executable, str(STUB), str(CANARY), "--timeout", "0.2", *args],
                          capture_output=True, text=True, timeout=30, env=env)
    assert "Traceback" not in proc.stderr, proc.stderr
    return proc.returncode, [line.strip() for line in proc.stdout.splitlines() if line.strip()]


def test_stub_sanity_all_blocked_paths_without_a_route_pass():
    code, out = run({ALLOW: "open", B1: "nopath"}, "--allow", ALLOW, "--block", B1)
    assert code == 0, out
    assert out.count("CANARY_OK") == 1


@pytest.mark.parametrize("allow_state", ["open", "refused"])
def test_a_refused_blocked_tcp_target_is_a_leak(allow_state):
    code, out = run({ALLOW: allow_state, B1: "refused"}, "--allow", ALLOW, "--block", B1)
    assert code != 0, out
    assert f"CANARY_LEAK {B1}" in out
    assert "CANARY_OK" not in out


def test_an_open_blocked_tcp_target_is_still_a_leak():
    code, out = run({ALLOW: "open", B1: "open"}, "--allow", ALLOW, "--block", B1)
    assert code != 0
    assert f"CANARY_LEAK {B1}" in out and "CANARY_OK" not in out


def test_only_the_reachable_blocked_target_is_named():
    code, out = run({ALLOW: "open", B1: "nopath", B2: "refused"},
                    "--allow", ALLOW, "--block", B1, "--block", B2)
    assert code != 0
    assert f"CANARY_LEAK {B2}" in out
    assert f"CANARY_LEAK {B1}" not in out
    assert "CANARY_OK" not in out


def test_every_refused_blocked_target_is_reported():
    code, out = run({ALLOW: "open", B1: "refused", B2: "refused"},
                    "--allow", ALLOW, "--block", B1, "--block", B2)
    assert code != 0
    assert f"CANARY_LEAK {B1}" in out and f"CANARY_LEAK {B2}" in out


@pytest.mark.parametrize("v6_state", ["refused", "open"])
def test_block_v6_reports_a_leak_unless_v6_has_no_path(v6_state):
    code, out = run({ALLOW: "open"}, "--allow", ALLOW, "--block-v6", v6=v6_state)
    assert code != 0, out
    assert "CANARY_LEAK v6" in out
    assert "CANARY_OK" not in out


def test_block_v6_with_no_v6_path_passes():
    code, out = run({ALLOW: "open"}, "--allow", ALLOW, "--block-v6", v6="nopath")
    assert code == 0, out
    assert out.count("CANARY_OK") == 1


def test_the_allowed_path_refused_at_tcp_level_still_passes_when_blocks_have_no_path():
    code, out = run({ALLOW: "refused", B1: "nopath"}, "--allow", ALLOW, "--block", B1,
                    "--block-v6", v6="nopath")
    assert code == 0, out
    assert "CANARY_OK" in out
