"""Round-2 security acceptance tests for subagent.bridge_proxy.BridgeProxy."""

from __future__ import annotations

import contextlib
import gzip
import http.client
import http.server
import json
import logging
import socket
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

import pytest

from subagent.bridge_proxy import BridgeProxy, Route

SLOT_TOKEN = "slot-" + "tok-" + "test-" + "001"
API_SECRET = "api-" + "key-" + "fake-" + "9999"
BARE_BEARER = "tok-" + "fake-" + "8888"
BEARER_SECRET = "Bea" + "rer " + BARE_BEARER
BARE_BASIC = "basic-" + "tok-" + "7777"
BASIC_SECRET = "Bas" + "ic " + BARE_BASIC


@dataclass
class UpstreamState:
    requests: list[dict[str, Any]] = field(default_factory=list)
    responder: Callable[[http.server.BaseHTTPRequestHandler, bytes], None] | None = None


class _FakeUpstreamServer(http.server.ThreadingHTTPServer):
    allow_reuse_address = True
    daemon_threads = True

    def __init__(self, state: UpstreamState) -> None:
        self.state = state
        super().__init__(("127.0.0.1", 0), _UpstreamHandler)


class _UpstreamHandler(http.server.BaseHTTPRequestHandler):
    def log_message(self, format: str, *args: object) -> None:
        return

    def _handle(self) -> None:
        length = int(self.headers.get("Content-Length", "0") or "0")
        body = self.rfile.read(length) if length > 0 else b""
        self.server.state.requests.append(  # type: ignore[attr-defined]
            {
                "method": self.command,
                "path": self.path,
                "headers": list(self.headers.items()),
                "body": body,
            }
        )
        responder = self.server.state.responder  # type: ignore[attr-defined]
        if responder is not None:
            responder(self, body)
            return
        payload = json.dumps({"ok": True}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def do_GET(self) -> None:
        self._handle()

    def do_POST(self) -> None:
        self._handle()

    def do_DELETE(self) -> None:
        self._handle()


@pytest.fixture()
def upstream():
    state = UpstreamState()
    server = _FakeUpstreamServer(state)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield server
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


def _request(
    port: int,
    method: str,
    path: str,
    *,
    headers: dict[str, str] | None = None,
    body: bytes = b"",
    timeout: float = 5,
) -> tuple[int, http.client.HTTPMessage, bytes]:
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=timeout)
    try:
        conn.request(method, path, body=body, headers=headers or {})
        resp = conn.getresponse()
        return resp.status, resp.headers, resp.read()
    finally:
        conn.close()


def _make_route(port: int, *, local: bool = True, default_max_tokens: int = 1) -> Route:
    return Route(
        name="llm",
        upstream_base=f"http://127.0.0.1:{port}",
        allow=[
            ("POST", r"/v1/messages", {"beta"}),
            ("GET", r"/v1/models", set()),
        ],
        inject_headers={"x-api-key": API_SECRET, "Authorization": BEARER_SECRET},
        local=local,
        default_max_tokens=default_max_tokens,
    )


def _make_proxy(
    upstream_port: int,
    *,
    allowed_sources: list[str] | None = None,
    max_request_bytes: int = 4096,
    max_response_bytes: int = 4096,
    max_requests: int = 20,
    max_tokens: int = 10_000,
    routes: list[Route] | None = None,
    resolver: Callable[[str], list[str]] | None = None,
    upstream_opener: Callable[..., Any] | None = None,
    default_max_tokens: int = 1,
    **extra_kwargs: Any,
) -> BridgeProxy:
    return BridgeProxy(
        routes if routes is not None else [_make_route(upstream_port, default_max_tokens=default_max_tokens)],
        bind_host="127.0.0.1",
        bind_port=0,
        slot_token=SLOT_TOKEN,
        allowed_sources=["127.0.0.1/32"] if allowed_sources is None else allowed_sources,
        max_request_bytes=max_request_bytes,
        max_response_bytes=max_response_bytes,
        max_requests=max_requests,
        max_tokens=max_tokens,
        resolver=resolver,
        upstream_opener=upstream_opener,
        **extra_kwargs,
    )


def test_b1_accept_encoding_identity_and_rejects_encoded_upstream(upstream) -> None:
    proxy = _make_proxy(upstream.server_port)
    proxy.start()
    try:
        hdrs = {"X-Slot-Token": SLOT_TOKEN, "Accept-Encoding": "gzip, deflate, br"}
        status1, _, _ = _request(proxy.port, "POST", "/llm/v1/messages", headers=hdrs, body=b"{}")
        assert status1 == 200
        seen_headers: dict[str, list[str]] = {}
        for name, val in upstream.state.requests[0]["headers"]:
            seen_headers.setdefault(name.lower(), []).append(val)
        assert seen_headers.get("accept-encoding") == ["identity"]

        def gzip_responder(handler: http.server.BaseHTTPRequestHandler, _body: bytes) -> None:
            payload = gzip.compress(json.dumps({"echo": API_SECRET}).encode())
            handler.send_response(200)
            handler.send_header("Content-Type", "application/json")
            handler.send_header("Content-Encoding", "gzip")
            handler.send_header("Content-Length", str(len(payload)))
            handler.end_headers()
            handler.wfile.write(payload)

        upstream.state.responder = gzip_responder
        status2, _, body2 = _request(
            proxy.port, "POST", "/llm/v1/messages", headers=hdrs, body=b"{}"
        )
        assert status2 == 502
        assert API_SECRET.encode() not in body2
    finally:
        proxy.stop()


def test_b2_redacts_bare_auth_secrets_sse_split_and_forward_exceptions(
    upstream, capsys, caplog
) -> None:
    secrets = (API_SECRET, BEARER_SECRET, BARE_BEARER, BASIC_SECRET, BARE_BASIC, SLOT_TOKEN)
    route = Route(
        name="llm",
        upstream_base=f"http://127.0.0.1:{upstream.server_port}",
        allow=[("POST", r"/v1/messages", set())],
        inject_headers={
            "x-api-key": API_SECRET,
            "Authorization": BEARER_SECRET,
            "X-Basic-Auth": BASIC_SECRET,
        },
        local=True,
        default_max_tokens=1,
    )

    def echo_401(handler: http.server.BaseHTTPRequestHandler, _body: bytes) -> None:
        payload = json.dumps(
            {"err": BARE_BEARER, "basic": BARE_BASIC, "api": API_SECRET, "slot": SLOT_TOKEN}
        ).encode()
        handler.send_response(401)
        handler.send_header("Content-Type", "application/json")
        handler.send_header("X-Err-Bearer", f"bare:{BARE_BEARER}")
        handler.send_header("X-Err-Basic", f"bare:{BARE_BASIC}")
        handler.send_header("Content-Length", str(len(payload)))
        handler.end_headers()
        handler.wfile.write(payload)

    def split_sse(handler: http.server.BaseHTTPRequestHandler, _body: bytes) -> None:
        handler.send_response(200)
        handler.send_header("Content-Type", "text/event-stream")
        handler.end_headers()
        handler.wfile.write(b"data: " + API_SECRET[:8].encode())
        handler.wfile.flush()
        time.sleep(0.01)
        handler.wfile.write(API_SECRET[8:].encode() + b"\n\n")
        handler.wfile.flush()
        handler.wfile.write(b"data: " + BARE_BEARER[:4].encode() + b"\n")
        handler.wfile.flush()
        handler.wfile.write(BARE_BEARER[4:].encode() + b"\n\n")
        handler.wfile.flush()

    def failing_opener(_host: str, _port: int) -> Any:
        raise RuntimeError(f"boom {API_SECRET} {BARE_BEARER} {BARE_BASIC} {SLOT_TOKEN}")

    proxy = _make_proxy(upstream.server_port, routes=[route])
    err_proxy = _make_proxy(upstream.server_port, routes=[route], upstream_opener=failing_opener)
    with caplog.at_level(logging.DEBUG):
        proxy.start()
        err_proxy.start()
        try:
            hdrs = {"X-Slot-Token": SLOT_TOKEN}
            upstream.state.responder = echo_401
            st1, h1, b1 = _request(proxy.port, "POST", "/llm/v1/messages", headers=hdrs, body=b"{}")
            assert st1 == 401

            upstream.state.responder = split_sse
            st2, h2, b2 = _request(proxy.port, "POST", "/llm/v1/messages", headers=hdrs, body=b"{}")
            assert st2 == 200

            st3, h3, b3 = _request(
                err_proxy.port, "POST", "/llm/v1/messages", headers=hdrs, body=b"{}"
            )
            assert st3 == 502

            blobs = [
                b1.decode("utf-8", errors="replace"),
                "\n".join(f"{k}: {v}" for k, v in h1.items()),
                b2.decode("utf-8", errors="replace"),
                b2.decode("utf-8", errors="replace").replace("\r", "").replace("\n", ""),
                "\n".join(f"{k}: {v}" for k, v in h2.items()),
                b3.decode("utf-8", errors="replace"),
                "\n".join(f"{k}: {v}" for k, v in h3.items()),
            ]
        finally:
            err_proxy.stop()
            proxy.stop()

    captured = capsys.readouterr()
    blobs.extend([captured.out, captured.err, caplog.text])
    for secret in secrets:
        for blob in blobs:
            assert secret not in blob


def test_b3_sse_usage_counts_toward_max_tokens(upstream) -> None:
    anthropic_sse = (
        b'event: message_start\n'
        b'data: {"type":"message_start","message":{"usage":{"input_tokens":30,"output_tokens":0}}}\n\n'
        b'event: message_delta\n'
        b'data: {"type":"message_delta","usage":{"output_tokens":25}}\n\n'
        b'event: message_stop\n'
        b'data: {"type":"message_stop"}\n\n'
    )
    openai_sse = (
        b'data: {"choices":[{"delta":{"content":"hi"}}]}\n\n'
        b'data: {"choices":[],"usage":{"prompt_tokens":20,"completion_tokens":25,"total_tokens":45}}\n\n'
        b'data: [DONE]\n\n'
    )
    streams = iter([anthropic_sse, openai_sse])

    def sse_responder(handler: http.server.BaseHTTPRequestHandler, _body: bytes) -> None:
        handler.send_response(200)
        handler.send_header("Content-Type", "text/event-stream")
        handler.end_headers()
        handler.wfile.write(next(streams))
        handler.wfile.flush()

    upstream.state.responder = sse_responder
    proxy = _make_proxy(upstream.server_port, max_requests=50, max_tokens=100)
    proxy.start()
    try:
        hdrs = {"X-Slot-Token": SLOT_TOKEN}
        assert _request(proxy.port, "POST", "/llm/v1/messages", headers=hdrs, body=b"{}")[0] == 200
        assert proxy.stats()["tokens_used"] == 55
        assert _request(proxy.port, "POST", "/llm/v1/messages", headers=hdrs, body=b"{}")[0] == 200
        assert proxy.stats()["tokens_used"] == 100

        status3, _, _ = _request(proxy.port, "POST", "/llm/v1/messages", headers=hdrs, body=b"{}")
        assert status3 == 429
        assert len(upstream.state.requests) == 2
    finally:
        proxy.stop()


def test_b4_concurrent_requests_enforce_max_requests_under_lock(upstream) -> None:
    n = 3

    def slow_responder(handler: http.server.BaseHTTPRequestHandler, _body: bytes) -> None:
        time.sleep(0.15)
        payload = json.dumps({"ok": True}).encode()
        handler.send_response(200)
        handler.send_header("Content-Type", "application/json")
        handler.send_header("Content-Length", str(len(payload)))
        handler.end_headers()
        handler.wfile.write(payload)

    upstream.state.responder = slow_responder
    proxy = _make_proxy(upstream.server_port, max_requests=n, max_tokens=10_000)
    proxy.start()
    try:
        barrier = threading.Barrier(3 * n)
        results: list[int] = []
        results_lock = threading.Lock()

        def worker() -> None:
            barrier.wait(timeout=5)
            status, _, _ = _request(
                proxy.port,
                "POST",
                "/llm/v1/messages",
                headers={"X-Slot-Token": SLOT_TOKEN},
                body=b"{}",
            )
            with results_lock:
                results.append(status)

        threads = [threading.Thread(target=worker) for _ in range(3 * n)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=10)

        assert len(results) == 3 * n
        forwarded = len(upstream.state.requests)
        assert 1 <= forwarded <= n
        assert results.count(200) == forwarded
        assert results.count(429) == 3 * n - forwarded
    finally:
        proxy.stop()


def test_b5_invalid_usage_values_ignored(upstream) -> None:
    cases: list[tuple[str, dict[str, Any]]] = [
        ("json", {"usage": {"total_tokens": 50}}),
        ("json", {"usage": {"total_tokens": -100}}),
        ("json", {"usage": {"input_tokens": -10, "output_tokens": 20}}),
        ("json", {"usage": {"input_tokens": 20, "output_tokens": -10}}),
        ("json", {"usage": {"total_tokens": 12.5}}),
        ("json", {"usage": {"total_tokens": "999"}}),
        ("json", {"usage": {"total_tokens": True}}),
        ("json", {"usage": {"input_tokens": True, "output_tokens": False}}),
        ("json", {"usage": {"total_tokens": 10**9 + 1}}),
        ("json", {"usage": {"input_tokens": 600_000_000, "output_tokens": 500_000_000}}),
        ("sse", {"usage": {"total_tokens": -50}}),
        ("sse", {"usage": {"total_tokens": 10**9 + 1}}),
        ("json", {"usage": {"total_tokens": 10}}),
    ]
    seq = iter(cases)

    def usage_responder(handler: http.server.BaseHTTPRequestHandler, _body: bytes) -> None:
        kind, body_obj = next(seq)
        handler.send_response(200)
        if kind == "sse":
            handler.send_header("Content-Type", "text/event-stream")
            handler.end_headers()
            handler.wfile.write(f"data: {json.dumps(body_obj)}\n\n".encode())
            handler.wfile.flush()
            return
        payload = json.dumps(body_obj).encode()
        handler.send_header("Content-Type", "application/json")
        handler.send_header("Content-Length", str(len(payload)))
        handler.end_headers()
        handler.wfile.write(payload)

    upstream.state.responder = usage_responder
    proxy = _make_proxy(upstream.server_port, max_requests=50, max_tokens=100, default_max_tokens=0)
    proxy.start()
    try:
        hdrs = {"X-Slot-Token": SLOT_TOKEN}
        assert _request(proxy.port, "POST", "/llm/v1/messages", headers=hdrs, body=b"{}")[0] == 200
        assert proxy.stats()["tokens_used"] == 50
        for _ in range(len(cases) - 2):
            assert _request(proxy.port, "POST", "/llm/v1/messages", headers=hdrs, body=b"{}")[0] == 200
            assert proxy.stats()["tokens_used"] == 50
        assert _request(proxy.port, "POST", "/llm/v1/messages", headers=hdrs, body=b"{}")[0] == 200
        assert proxy.stats()["tokens_used"] == 60
    finally:
        proxy.stop()


def test_b6_oversized_response_and_sse_line_cut_without_overreading(upstream) -> None:
    max_resp = 1024
    byte_limit = max_resp + 64 * 1024
    sent_counts = {"json": 0, "sse": 0}
    mode = {"kind": "json"}

    def flood_responder(handler: http.server.BaseHTTPRequestHandler, _body: bytes) -> None:
        with contextlib.suppress(OSError):
            handler.connection.setsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF, 4096)
        handler.send_response(200)
        if mode["kind"] == "json":
            handler.send_header("Content-Type", "application/json")
            handler.close_connection = True
            handler.end_headers()
        else:
            handler.send_header("Content-Type", "text/event-stream")
            handler.end_headers()
            handler.wfile.write(b"data: ")
            handler.wfile.flush()
            sent_counts["sse"] += 6
        chunk = b"x" * 4096
        for _ in range(64):
            try:
                handler.wfile.write(chunk)
                handler.wfile.flush()
                sent_counts[mode["kind"]] += len(chunk)
                time.sleep(0.002)
            except OSError:
                break

    upstream.state.responder = flood_responder
    proxy = _make_proxy(upstream.server_port, max_response_bytes=max_resp)
    proxy.start()
    try:
        hdrs = {"X-Slot-Token": SLOT_TOKEN}
        st1, _, _ = _request(proxy.port, "POST", "/llm/v1/messages", headers=hdrs, body=b"{}")
        assert st1 == 502
        assert proxy.stats()["responses_cut"] >= 1
        assert sent_counts["json"] <= byte_limit

        mode["kind"] = "sse"
        conn = http.client.HTTPConnection("127.0.0.1", proxy.port, timeout=5)
        try:
            conn.request("POST", "/llm/v1/messages", body=b"{}", headers=hdrs)
            resp = conn.getresponse()
            received = bytearray()
            try:
                received.extend(resp.read())
            except http.client.IncompleteRead as exc:
                received.extend(exc.partial)
            assert len(received) <= max_resp
            assert proxy.stats()["responses_cut"] >= 2
            assert sent_counts["sse"] <= byte_limit
        finally:
            conn.close()
    finally:
        proxy.stop()


def test_b7_client_timeout_and_max_connections(upstream) -> None:
    entered = 0
    entered_lock = threading.Lock()
    two_active = threading.Event()
    release = threading.Event()

    def hold_responder(handler: http.server.BaseHTTPRequestHandler, _body: bytes) -> None:
        nonlocal entered
        with entered_lock:
            entered += 1
            if entered >= 2:
                two_active.set()
        release.wait(timeout=5)
        payload = json.dumps({"ok": True}).encode()
        handler.send_response(200)
        handler.send_header("Content-Type", "application/json")
        handler.send_header("Content-Length", str(len(payload)))
        handler.end_headers()
        handler.wfile.write(payload)

    upstream.state.responder = hold_responder
    proxy = _make_proxy(upstream.server_port, client_timeout=0.5, max_connections=2)
    proxy.start()
    threads: list[threading.Thread] = []
    try:
        sock = socket.create_connection(("127.0.0.1", proxy.port), timeout=2.5)
        try:
            while True:
                try:
                    chunk = sock.recv(1024)
                except ConnectionError:
                    break
                if not chunk:
                    break
        finally:
            sock.close()

        hdrs = {"X-Slot-Token": SLOT_TOKEN}
        for _ in range(2):
            thread = threading.Thread(
                target=_request,
                args=(proxy.port, "POST", "/llm/v1/messages"),
                kwargs={"headers": hdrs, "body": b"{}", "timeout": 5},
            )
            thread.start()
            threads.append(thread)

        assert two_active.wait(timeout=3)
        conn3 = http.client.HTTPConnection("127.0.0.1", proxy.port, timeout=1.5)
        try:
            try:
                conn3.request("POST", "/llm/v1/messages", body=b"{}", headers=hdrs)
                resp3 = conn3.getresponse()
                assert resp3.status == 503
            except (ConnectionError, http.client.HTTPException):
                pass
        finally:
            conn3.close()
    finally:
        release.set()
        for thread in threads:
            thread.join(timeout=5)
        proxy.stop()


def test_b8_upstream_base_prefix_and_path_query_normalization(upstream) -> None:
    route = Route(
        name="llm",
        upstream_base=f"http://127.0.0.1:{upstream.server_port}/v1",
        allow=[
            ("POST", r"/messages", {"beta"}),
            ("GET", r"/(?!admin).+", set()),
            ("GET", r"/files/.+", set()),
        ],
        inject_headers={"x-api-key": API_SECRET},
        local=True,
        default_max_tokens=1,
    )
    proxy = _make_proxy(upstream.server_port, routes=[route])
    proxy.start()
    try:
        hdrs = {"X-Slot-Token": SLOT_TOKEN}
        ok_status, _, _ = _request(
            proxy.port, "POST", "/llm/messages?beta=1", headers=hdrs, body=b"{}"
        )
        assert ok_status == 200
        assert len(upstream.state.requests) == 1
        assert upstream.state.requests[0]["path"] == "/v1/messages?beta=1"

        bad_requests = [
            ("GET", "/llm/files/%2e%2e/secret", b""),
            ("GET", "/llm/files/%252e%252e/secret", b""),
            ("GET", "/llm/files/./report", b""),
            ("GET", "/llm/%61dmin", b""),
            ("GET", "/llm/files/sub%2ffile", b""),
            ("POST", "/llm/messages?beta=1;admin=1", b"{}"),
        ]
        for method, path, body in bad_requests:
            bad_status, _, _ = _request(proxy.port, method, path, headers=hdrs, body=body)
            assert bad_status == 403, f"expected 403 for {method} {path}, got {bad_status}"
        assert len(upstream.state.requests) == 1
    finally:
        proxy.stop()
