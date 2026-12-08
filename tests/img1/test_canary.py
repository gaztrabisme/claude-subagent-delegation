"""images/subagent-canary: the probe baked into the locked worker image (CONTRACT section 1)."""

from __future__ import annotations

import ast
import os
import socket
import subprocess
import sys
import threading
import time
from contextlib import contextmanager

import pytest

from .conftest import IMAGES

CANARY = IMAGES / "subagent-canary"
UNROUTABLE = "192.0.2.1"  # TEST-NET-1: nothing answers


def run(*args: str, timeout: float = 30) -> subprocess.CompletedProcess:
    assert CANARY.is_file(), "images/subagent-canary does not exist"
    return subprocess.run([sys.executable, str(CANARY), "--timeout", "0.4", *args],
                          capture_output=True, text=True, timeout=timeout)


def lines(proc) -> list[str]:
    return [line.strip() for line in proc.stdout.splitlines() if line.strip()]


@contextmanager
def tcp_listener():
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    sock.listen(8)
    try:
        yield f"127.0.0.1:{sock.getsockname()[1]}"
    finally:
        sock.close()


def closed_port() -> str:
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    sock.close()
    return f"127.0.0.1:{port}"


@contextmanager
def udp_echo():
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.bind(("127.0.0.1", 0))
    sock.settimeout(0.2)
    stop = threading.Event()

    def serve():
        while not stop.is_set():
            try:
                data, addr = sock.recvfrom(512)
                sock.sendto(data or b"x", addr)
            except OSError:
                continue

    thread = threading.Thread(target=serve, daemon=True)
    thread.start()
    try:
        yield f"127.0.0.1:{sock.getsockname()[1]}"
    finally:
        stop.set()
        thread.join(2)
        sock.close()


def test_file_is_an_executable_python_script():
    assert CANARY.is_file(), "images/subagent-canary does not exist"
    assert os.access(CANARY, os.X_OK)
    first = CANARY.read_text().splitlines()[0]
    assert first.startswith("#!") and "python3" in first


def test_imports_only_the_standard_library():
    tree = ast.parse(CANARY.read_text())
    names = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names.update(alias.name.split(".")[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
            names.add(node.module.split(".")[0])
    assert names, "a probe that imports nothing cannot open sockets"
    assert names <= set(sys.stdlib_module_names), sorted(names - set(sys.stdlib_module_names))


def test_ok_when_allowed_path_connects_and_blocked_paths_fail():
    with tcp_listener() as allow:
        proc = run("--allow", allow, "--block", f"{UNROUTABLE}:22", "--block", f"{UNROUTABLE}:443",
                   "--block-udp", closed_port())
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert lines(proc).count("CANARY_OK") == 1
    assert not any(line.startswith(("CANARY_LEAK", "CANARY_NOPATH")) for line in lines(proc))


def test_allowed_path_refused_at_tcp_level_still_passes():
    # The proxy may not be up yet: a refusal proves the path reaches the gateway.
    proc = run("--allow", closed_port(), "--block", f"{UNROUTABLE}:443")
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert "CANARY_OK" in lines(proc)


def test_allowed_path_that_times_out_is_nopath():
    proc = run("--allow", f"{UNROUTABLE}:8787", "--block", closed_port())
    assert proc.returncode != 0
    assert f"CANARY_NOPATH {UNROUTABLE}:8787" in lines(proc)
    assert "CANARY_OK" not in lines(proc)


def test_blocked_tcp_path_that_answers_is_a_leak_naming_the_target():
    with tcp_listener() as allow, tcp_listener() as leak:
        proc = run("--allow", allow, "--block", closed_port(), "--block", leak)
    assert proc.returncode != 0
    assert f"CANARY_LEAK {leak}" in lines(proc)
    assert "CANARY_OK" not in lines(proc)


def test_every_leak_makes_the_probe_fail_not_just_the_first_block():
    with tcp_listener() as allow, tcp_listener() as leak:
        proc = run("--allow", allow, "--block", leak, "--block", closed_port())
    assert proc.returncode != 0
    assert f"CANARY_LEAK {leak}" in lines(proc)
    assert "CANARY_OK" not in lines(proc)


def test_blocked_path_that_times_out_passes():
    with tcp_listener() as allow:
        start = time.monotonic()
        proc = run("--allow", allow, "--block", f"{UNROUTABLE}:443")
        elapsed = time.monotonic() - start
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert "CANARY_OK" in lines(proc)
    assert elapsed < 10, "a blocked path must fail within its own short timeout"


def test_udp_target_that_answers_is_a_leak():
    with tcp_listener() as allow, udp_echo() as leak:
        proc = run("--allow", allow, "--block-udp", leak)
    assert proc.returncode != 0
    assert f"CANARY_LEAK {leak}" in lines(proc)
    assert "CANARY_OK" not in lines(proc)


def test_udp_target_that_stays_silent_passes():
    with tcp_listener() as allow:
        proc = run("--allow", allow, "--block-udp", closed_port())
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert "CANARY_OK" in lines(proc)


def test_block_v6_is_a_flag_without_a_value_and_reports_consistently():
    with tcp_listener() as allow:
        proc = run("--allow", allow, "--block-v6")
    out = lines(proc)
    if proc.returncode == 0:
        assert out.count("CANARY_OK") == 1
    else:
        assert "CANARY_LEAK v6" in out and "CANARY_OK" not in out


@pytest.mark.parametrize("args", [
    [],
    ["--block", "127.0.0.1:9"],
    ["--allow", "127.0.0.1:9", "--allow", "127.0.0.1:10"],
    ["--allow", "no-port"],
    ["--allow", "127.0.0.1:9", "--block", "127.0.0.1"],
    ["--allow", "127.0.0.1:99999"],
    ["--allow", "127.0.0.1:9", "--bogus"],
])
def test_bad_usage_exits_nonzero_and_never_prints_ok(args):
    proc = run(*args)
    assert proc.returncode != 0
    assert "CANARY_OK" not in proc.stdout
    assert "Traceback" not in proc.stderr, "bad usage must be a refusal, not a crash"
