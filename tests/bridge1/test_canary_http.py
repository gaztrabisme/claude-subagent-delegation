"""SPEC 1a: images/subagent-canary --http HOST:PORT requires a real HTTP status line back.

The real canary script runs as a subprocess against 127.0.0.1 listeners (offline)."""

from __future__ import annotations

import re
import subprocess
import sys

import pytest

from .conftest import ANSWERING, CANARY, UNREACHABLE

SECRET_ENV = {
    "ANTHROPIC_API_KEY": "sk-ant-canarysecret-7d1e",
    "ANTHROPIC_AUTH_TOKEN": "slot-token-canary-9b3c2a1f",
    "OMLX_API_KEY": "omlx-canarysecret-44aa",
}


def run_canary(*args: str, env: dict | None = None) -> subprocess.CompletedProcess:
    full_env = {"PATH": "/usr/bin:/bin", **(env or {})}
    return subprocess.run([sys.executable, str(CANARY), *args], capture_output=True,
                          text=True, env=full_env, timeout=30)


def lines(proc: subprocess.CompletedProcess) -> list[str]:
    return [ln.strip() for ln in proc.stdout.splitlines() if ln.strip()]


def probe(addr: str, timeout: str = "1", env: dict | None = None):
    return run_canary("--allow", addr, "--http", addr, "--timeout", timeout, env=env)


@pytest.mark.parametrize("mode", sorted(ANSWERING))
def test_an_http_status_line_passes(listener, mode):
    srv = listener(mode)
    proc = probe(srv.address)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert "CANARY_OK" in lines(proc)
    assert not any(ln.startswith("CANARY_BRIDGE_UNREACHABLE") for ln in lines(proc))
    assert len(srv.requests()) == 1, "the probe must send exactly one HTTP request"


@pytest.mark.parametrize("mode", UNREACHABLE)
def test_a_bridge_that_does_not_answer_http_fails(listener, mode):
    srv = listener(mode)
    proc = probe(srv.address)
    out = lines(proc)
    assert proc.returncode != 0, out
    assert "CANARY_OK" not in out
    hits = [ln for ln in out if ln.startswith("CANARY_BRIDGE_UNREACHABLE")]
    assert hits, out
    assert hits[0].split()[1] == srv.address, hits[0]


def test_a_hanging_bridge_fails_within_the_timeout(listener):
    import time

    srv = listener("hang")
    started = time.monotonic()
    proc = probe(srv.address, timeout="0.5")
    assert proc.returncode != 0
    assert time.monotonic() - started < 10


def test_the_probe_request_is_a_plain_http_request_line(listener):
    srv = listener("http403")
    proc = probe(srv.address)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    (request,) = srv.requests()
    first = request.split(b"\r\n", 1)[0].decode("latin-1")
    assert re.fullmatch(r"[A-Z]+ \S+ HTTP/1\.[01]", first), first


def test_the_probe_sends_no_credentials(listener):
    srv = listener("http401")
    proc = probe(srv.address, env=SECRET_ENV)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    (request,) = srv.requests()
    text = request.decode("latin-1")
    headers = [ln.split(":", 1)[0].strip().lower() for ln in text.split("\r\n")[1:] if ":" in ln]
    for name in ("authorization", "x-api-key", "x-slot-token", "proxy-authorization"):
        assert name not in headers, f"probe sent a {name} header"
    for value in SECRET_ENV.values():
        assert value not in text, "probe sent a secret from its environment"
    assert "Bearer" not in text


def test_a_malformed_http_target_is_a_usage_error(listener):
    srv = listener("http403")
    proc = run_canary("--allow", srv.address, "--http", "no-port-here")
    assert proc.returncode == 2
    assert "usage error" in proc.stderr
    assert "CANARY_OK" not in lines(proc)


def test_without_http_the_allow_path_keeps_its_tcp_meaning(listener):
    """Unchanged (IMG-1/IMG-1b): --allow alone passes on a TCP-refused path and sends nothing."""
    srv = listener("refused")
    proc = run_canary("--allow", srv.address, "--timeout", "1")
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert "CANARY_OK" in lines(proc)
