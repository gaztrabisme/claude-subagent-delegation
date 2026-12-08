"""P4a fixtures: a scripted fake upstream on 127.0.0.1, Gemini and Anthropic routes, and a
BridgeProxy factory. Offline: every socket is on loopback. No real key value appears here;
the "real" upstream key is an obvious fake. See SPEC.md.
"""

from __future__ import annotations

import contextlib
import http.client
import http.server
import json
import socket
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

import pytest

from subagent.bridge_proxy import BridgeProxy, Route
from tests.p2_isolation.conftest import (  # noqa: F401
    TOKEN,
    backend,
    cfg,
    fake,
    lock_file,
    make_cfg,
    new_slot,
    worktree,
)

# The per-run slot token the worker holds (in GEMINI_API_KEY inside the VM).
SLOT = "slot-tok-p4a-" + "0123456789abcdef"
# Same length as SLOT, so a constant-time compare is reached for it.
WRONG_SLOT = "slot-tok-p4a-" + "fedcba9876543210"
# The host-side upstream key the route injects. Obviously fake; never a real key.
FAKE_GEMINI_KEY = "FAKE-gemini-" + "upstream-key-" + "not-real-0000"
FAKE_ANTHROPIC_KEY = "FAKE-anthropic-" + "upstream-key-" + "not-real-1111"

API_KEY_HEADER = "x-goog-api-key"
GEMINI_MODEL_PATH = "/v1beta/models/gemini-3.6-flash:streamGenerateContent"
GEMINI_PATH = GEMINI_MODEL_PATH + "?alt=sse"
GEMINI_ALLOW = [("POST", r"/v1beta/models/[A-Za-z0-9.\-]+:streamGenerateContent", {"alt"})]

GEMINI_BODY = json.dumps({
    "contents": [{"role": "user", "parts": [{"text": "say ok"}]}],
    "generationConfig": {"maxOutputTokens": 2048},
}).encode()
GEMINI_BODY_NO_CAP = json.dumps({
    "contents": [{"role": "user", "parts": [{"text": "say ok"}]}],
}).encode()
ANTHROPIC_BODY = json.dumps({
    "model": "claude-x", "max_tokens": 64,
    "messages": [{"role": "user", "content": "hi"}],
}).encode()


@dataclass
class Seen:
    method: str
    path: str
    headers: list[tuple[str, str]]
    body: bytes

    def lower(self) -> dict[str, list[str]]:
        out: dict[str, list[str]] = {}
        for name, value in self.headers:
            out.setdefault(name.lower(), []).append(value)
        return out


@dataclass
class UpstreamState:
    seen: list[Seen] = field(default_factory=list)
    responder: Callable[[http.server.BaseHTTPRequestHandler, bytes], None] | None = None


class _Server(http.server.ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, state: UpstreamState) -> None:
        self.state = state
        super().__init__(("127.0.0.1", 0), _Handler)


class _Handler(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *args: object) -> None:
        return

    def _handle(self) -> None:
        length = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(length) if length > 0 else b""
        state: UpstreamState = self.server.state  # type: ignore[attr-defined]
        state.seen.append(Seen(self.command, self.path, list(self.headers.items()), body))
        if state.responder is not None:
            state.responder(self, body)
            return
        payload = b'{"ok": true}'
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.send_header("Connection", "close")
        self.end_headers()
        self.wfile.write(payload)

    do_GET = _handle
    do_POST = _handle


@pytest.fixture
def upstream():
    state = UpstreamState()
    server = _Server(state)
    thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05},
                              daemon=True)
    thread.start()
    try:
        yield server
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


def sse_responder(chunks: list[bytes], *, chunked: bool = False, delay: float = 0.0,
                  extra_headers: dict[str, str] | None = None):
    """Answer with text/event-stream. Each item of `chunks` is written and flushed on its own
    (as its own HTTP chunk when `chunked`), so a value can be split across writes."""

    def respond(handler: http.server.BaseHTTPRequestHandler, _body: bytes) -> None:
        handler.send_response(200)
        handler.send_header("Content-Type", "text/event-stream")
        for name, value in (extra_headers or {}).items():
            handler.send_header(name, value)
        if chunked:
            handler.send_header("Transfer-Encoding", "chunked")
        handler.send_header("Connection", "close")
        handler.end_headers()
        for piece in chunks:
            if chunked:
                handler.wfile.write(f"{len(piece):x}\r\n".encode() + piece + b"\r\n")
            else:
                handler.wfile.write(piece)
            handler.wfile.flush()
            if delay:
                time.sleep(delay)
        if chunked:
            handler.wfile.write(b"0\r\n\r\n")
            handler.wfile.flush()
        handler.close_connection = True

    return respond


def json_responder(payload: bytes, status: int = 200, extra_headers: dict[str, str] | None = None):
    def respond(handler: http.server.BaseHTTPRequestHandler, _body: bytes) -> None:
        handler.send_response(status)
        handler.send_header("Content-Type", "application/json")
        for name, value in (extra_headers or {}).items():
            handler.send_header(name, value)
        handler.send_header("Content-Length", str(len(payload)))
        handler.send_header("Connection", "close")
        handler.end_headers()
        handler.wfile.write(payload)

    return respond


def gemini_event(total: int | Any, *, text: str = "ok", prompt: int = 9141) -> bytes:
    # A well-formed total carries its parts; a malformed one stands alone, so no fallback
    # arithmetic on the parts can stand in for it.
    usage: dict[str, Any] = {"totalTokenCount": total}
    if isinstance(total, int) and not isinstance(total, bool) and 0 <= total <= 10**9:
        usage["promptTokenCount"] = min(prompt, total)
        usage["candidatesTokenCount"] = max(0, total - prompt)
    event = {
        "candidates": [{"content": {"role": "model", "parts": [{"text": text}]}}],
        "usageMetadata": usage,
        "modelVersion": "gemini-3.6-flash",
    }
    return b"data: " + json.dumps(event, separators=(",", ":")).encode() + b"\r\n\r\n"


def gemini_route(upstream, *, name: str = "gemini", inject: dict[str, str] | None = None,
                 default_max_tokens: int | None = 4096) -> Route:
    return Route(
        name=name,
        upstream_base=f"http://127.0.0.1:{upstream.server_port}",
        allow=GEMINI_ALLOW,
        inject_headers=dict(inject) if inject is not None else {API_KEY_HEADER: FAKE_GEMINI_KEY},
        local=True,
        default_max_tokens=default_max_tokens,
    )


def anthropic_route(upstream, *, name: str = "anthropic") -> Route:
    return Route(
        name=name,
        upstream_base=f"http://127.0.0.1:{upstream.server_port}",
        allow=[("POST", r"/v1/messages", set())],
        inject_headers={"x-api-key": FAKE_ANTHROPIC_KEY},
        local=True,
        default_max_tokens=1,
    )


def make_proxy(routes: list[Route], *, api_key_header: str | None = API_KEY_HEADER,
               bearer_auth: bool = True, default_route: str | None = "__first__",
               max_tokens: int = 1_000_000, max_requests: int = 50,
               max_response_bytes: int = 1 << 20, allowed_sources: list[str] | None = None,
               start: bool = True) -> BridgeProxy:
    kwargs: dict[str, Any] = {}
    if api_key_header is not None:
        kwargs["api_key_header"] = api_key_header
    proxy = BridgeProxy(
        routes,
        bind_host="127.0.0.1",
        bind_port=0,
        slot_token=SLOT,
        allowed_sources=allowed_sources if allowed_sources is not None else ["127.0.0.1/32"],
        max_request_bytes=1 << 20,
        max_response_bytes=max_response_bytes,
        max_requests=max_requests,
        max_tokens=max_tokens,
        bearer_auth=bearer_auth,
        default_route=routes[0].name if default_route == "__first__" else default_route,
        **kwargs,
    )
    if start:
        proxy.start()
    return proxy


@pytest.fixture
def proxies():
    """Collects started proxies and stops them at teardown."""
    made: list[BridgeProxy] = []
    yield made
    for proxy in made:
        with contextlib.suppress(Exception):
            proxy.stop()


def send(port: int, path: str = GEMINI_PATH, *, headers: list[tuple[str, str]] | dict[str, str] | None = None,
         body: bytes = GEMINI_BODY, method: str = "POST") -> tuple[int, list[tuple[str, str]], bytes]:
    """One request. `headers` may be a list of pairs so a name can repeat."""
    pairs = list(headers.items()) if isinstance(headers, dict) else list(headers or [])
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    try:
        conn.putrequest(method, path, skip_accept_encoding=True)
        for name, value in pairs:
            conn.putheader(name, value)
        if body or method == "POST":
            conn.putheader("Content-Type", "application/json")
            conn.putheader("Content-Length", str(len(body)))
        conn.endheaders(body if body else None)
        resp = conn.getresponse()
        data = resp.read()
        return resp.status, list(resp.getheaders()), data
    finally:
        conn.close()


def raw_exchange(port: int, request: bytes) -> bytes:
    """Write raw bytes, return everything the proxy answers until it closes."""
    with socket.create_connection(("127.0.0.1", port), timeout=5) as sock:
        sock.sendall(request)
        out = b""
        try:
            while True:
                chunk = sock.recv(65536)
                if not chunk:
                    break
                out += chunk
        except OSError:
            pass
        return out


def status_of(raw: bytes) -> int:
    line = raw.split(b"\r\n", 1)[0].split()
    return int(line[1]) if len(line) >= 2 and line[1].isdigit() else -1


def wait_tokens(proxy: BridgeProxy, expected: int, timeout: float = 2.0) -> int:
    """tokens_used once it equals `expected`, or its last value after `timeout`."""
    deadline = time.monotonic() + timeout
    value = proxy.stats()["tokens_used"]
    while time.monotonic() < deadline:
        value = proxy.stats()["tokens_used"]
        if value == expected:
            return value
        time.sleep(0.02)
    return value
