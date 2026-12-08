"""SPEC 1c and 3: the real BridgeProxy answers the canary's probe without forwarding, and a client
socket that dies before or during the request line costs one log line, not a traceback.

The bridge binds 127.0.0.1; faults are injected by wrapping the socket that
socketserver.TCPServer.get_request returns. Offline."""

from __future__ import annotations

import contextlib
import errno
import logging
import os
import socket
import socketserver
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from subagent.bridge_proxy import BridgeProxy, Route

from .conftest import CANARY

SLOT_TOKEN = "bridge1-slot-token-5e6f7a8b9c0d"


class _Upstream:
    def __init__(self) -> None:
        hits: list[str] = []
        self.hits = hits

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                return

            def _any(self):
                hits.append(self.path)
                self.send_response(200)
                self.send_header("Content-Length", "2")
                self.end_headers()
                self.wfile.write(b"{}")

            do_GET = do_POST = _any

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def close(self) -> None:
        self.server.shutdown()
        self.server.server_close()


@pytest.fixture
def upstream():
    item = _Upstream()
    yield item
    item.close()


@pytest.fixture
def make_proxy(upstream):
    made: list[BridgeProxy] = []

    def build(**over) -> BridgeProxy:
        route = Route(
            name="up",
            upstream_base=f"http://127.0.0.1:{upstream.port}",
            allow=[("POST", "/v1/messages", set())],
            inject_headers={},
            local=True,
        )
        params = {
            "bind_host": "127.0.0.1", "bind_port": 0, "slot_token": SLOT_TOKEN,
            "allowed_sources": ["127.0.0.0/8"], "max_request_bytes": 1 << 20,
            "max_response_bytes": 1 << 20, "max_requests": 10, "max_tokens": 100000,
            "bearer_auth": True, "default_route": "up", "client_timeout": 5.0,
        }
        params.update(over)
        proxy = BridgeProxy([route], **params)
        proxy.start()
        made.append(proxy)
        return proxy

    yield build
    for proxy in made:
        proxy.stop()


def plain_request(port: int) -> bytes:
    with socket.create_connection(("127.0.0.1", port), timeout=5) as sock:
        sock.sendall(b"GET / HTTP/1.1\r\nHost: bridge\r\nConnection: close\r\n\r\n")
        data = b""
        while True:
            chunk = sock.recv(4096)
            if not chunk:
                break
            data += chunk
    return data


# --- 1c: the real bridge answers the probe ------------------------------------------------------


def test_the_real_bridge_answers_the_canary_probe_without_forwarding(make_proxy, upstream):
    proxy = make_proxy()
    target = f"127.0.0.1:{proxy.port}"
    proc = subprocess.run(
        [sys.executable, str(CANARY), "--allow", target, "--http", target, "--timeout", "2"],
        capture_output=True, text=True, env={"PATH": "/usr/bin:/bin"}, timeout=30,
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert "CANARY_OK" in proc.stdout.split()
    assert upstream.hits == [], "the probe must never be forwarded upstream"
    assert proxy.stats()["requests_forwarded"] == 0


# --- 3: log hygiene -------------------------------------------------------------------------------


class _Faulty(socket.socket):
    """An accepted socket whose reads fail: at once ("before") or after a partial request line."""

    def __init__(self, raw: socket.socket, timing: str, err: int) -> None:
        super().__init__(raw.family, raw.type, raw.proto, fileno=raw.detach())
        self._timing = timing
        self._err = err
        self._served = False

    def _fail(self):
        raise OSError(self._err, os.strerror(self._err))

    def recv_into(self, buffer, nbytes=0, flags=0):
        if self._timing == "during" and not self._served:
            self._served = True
            data = b"POST /v1/mes"
            buffer[: len(data)] = data
            return len(data)
        self._fail()

    def recv(self, bufsize, flags=0):
        if self._timing == "during" and not self._served:
            self._served = True
            return b"POST /v1/mes"[:bufsize]
        self._fail()


@pytest.fixture
def faults(monkeypatch):
    """Queue of (timing, errno) applied to the next accepted connections, in order."""
    plan: list[tuple[str, int]] = []
    real = socketserver.TCPServer.get_request

    def get_request(self):
        sock, addr = real(self)
        if plan:
            timing, err = plan.pop(0)
            return _Faulty(sock, timing, err), addr
        return sock, addr

    monkeypatch.setattr(socketserver.TCPServer, "get_request", get_request)
    return plan


def subagent_records(caplog) -> list[logging.LogRecord]:
    return [r for r in caplog.records
            if r.name == "subagent" or r.name.startswith("subagent.")]


def poke(port: int) -> None:
    """Connect and wait for the bridge to drop the connection."""
    with socket.create_connection(("127.0.0.1", port), timeout=5) as sock, \
            contextlib.suppress(OSError):
        sock.recv(1)


def wait_for(predicate, limit: float = 3.0) -> bool:
    deadline = time.monotonic() + limit
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.02)
    return predicate()


@pytest.mark.parametrize("timing", ["before", "during"])
@pytest.mark.parametrize("err", [errno.ENOTCONN, errno.ECONNRESET],
                         ids=["ENOTCONN", "ECONNRESET"])
def test_a_dead_client_socket_costs_one_concise_log_line(make_proxy, faults, caplog, capfd,
                                                         timing, err):
    caplog.set_level(logging.DEBUG)
    proxy = make_proxy()
    faults.append((timing, err))
    poke(proxy.port)
    assert wait_for(lambda: len(subagent_records(caplog)) >= 1), "no log line was written"
    time.sleep(0.2)
    records = subagent_records(caplog)
    assert len(records) == 1, [r.getMessage() for r in records]
    record = records[0]
    message = record.getMessage()
    assert "\n" not in message
    assert errno.errorcode[err] in message, message
    assert record.levelno <= logging.WARNING
    assert not record.exc_info
    err_text = capfd.readouterr().err
    assert "Traceback" not in err_text, err_text
    assert "Exception occurred during processing" not in err_text, err_text


@pytest.mark.parametrize("timing", ["before", "during"])
def test_dead_sockets_free_their_connection_slot(make_proxy, faults, timing):
    proxy = make_proxy(max_connections=1)
    for err in (errno.ENOTCONN, errno.ECONNRESET, errno.ENOTCONN):
        faults.append((timing, err))
        poke(proxy.port)
    # poke returns once the bridge has closed the connection; give the handler thread a moment.
    time.sleep(0.2)
    reply = plain_request(proxy.port)
    status = reply.split(b"\r\n", 1)[0]
    assert status.startswith(b"HTTP/1."), reply[:80]
    assert b" 503" not in status, "the connection slot leaked"
    assert b" 403" in status, status
