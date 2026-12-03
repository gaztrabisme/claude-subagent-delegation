"""Acceptance tests for subagent.bridge_proxy.BridgeProxy."""

from __future__ import annotations

import http.client
import http.server
import json
import logging
import threading
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

import pytest

from subagent.bridge_proxy import BridgeProxy, Route

SLOT_TOKEN = "slot-" + "tok-" + "test-" + "001"
API_SECRET = "api-" + "key-" + "fake-" + "9999"
BEARER_SECRET = "Bea" + "rer " + "tok-" + "fake-" + "8888"


@dataclass
class UpstreamState:
    requests: list[dict[str, Any]] = field(default_factory=list)
    responder: Callable[[http.server.BaseHTTPRequestHandler, bytes], None] | None = None


class _FakeUpstreamServer(http.server.ThreadingHTTPServer):
    allow_reuse_address = True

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
) -> tuple[int, http.client.HTTPMessage, bytes]:
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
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
) -> BridgeProxy:
    return BridgeProxy(
        routes if routes is not None else [_make_route(upstream_port)],
        bind_host="127.0.0.1",
        bind_port=0,
        slot_token=SLOT_TOKEN,
        allowed_sources=["127.0.0.1/32"] if allowed_sources is None else allowed_sources,
        max_request_bytes=max_request_bytes,
        max_response_bytes=max_response_bytes,
        max_requests=max_requests,
        max_tokens=max_tokens,
        resolver=resolver,
    )


def test_rule1_missing_or_wrong_slot_token_returns_403(upstream) -> None:
    proxy = _make_proxy(upstream.server_port)
    proxy.start()
    try:
        status_missing, _, _ = _request(proxy.port, "POST", "/llm/v1/messages", body=b"{}")
        status_wrong, _, _ = _request(
            proxy.port,
            "POST",
            "/llm/v1/messages",
            headers={"X-Slot-Token": "wrong-" + "tok"},
            body=b"{}",
        )
        assert status_missing == 403
        assert status_wrong == 403
        assert upstream.state.requests == []
    finally:
        proxy.stop()


def test_rule2_disallowed_source_address_returns_403(upstream) -> None:
    proxy = _make_proxy(upstream.server_port, allowed_sources=["10.200.0.0/16"])
    proxy.start()
    try:
        status, _, _ = _request(
            proxy.port,
            "POST",
            "/llm/v1/messages",
            headers={"X-Slot-Token": SLOT_TOKEN},
            body=b"{}",
        )
        assert status == 403
        assert upstream.state.requests == []
    finally:
        proxy.stop()


def test_rule3_route_method_path_and_query_allowlist(upstream) -> None:
    proxy = _make_proxy(upstream.server_port)
    proxy.start()
    try:
        hdrs = {"X-Slot-Token": SLOT_TOKEN}
        assert _request(proxy.port, "POST", "/unknown/v1/messages", headers=hdrs, body=b"{}")[0] == 404
        assert _request(proxy.port, "DELETE", "/llm/v1/messages", headers=hdrs)[0] == 403
        assert _request(proxy.port, "GET", "/llm/v1/messages", headers=hdrs)[0] == 403
        assert _request(proxy.port, "POST", "/llm/v1/admin", headers=hdrs, body=b"{}")[0] == 403
        assert _request(proxy.port, "POST", "/llm/v1/messages?extra=1", headers=hdrs, body=b"{}")[0] == 403
        assert _request(proxy.port, "POST", "/llm/v1/../v1/messages", headers=hdrs, body=b"{}")[0] == 403
        assert upstream.state.requests == []

        ok_status, _, _ = _request(
            proxy.port, "POST", "/llm/v1/messages?beta=true", headers=hdrs, body=b"{}"
        )
        assert ok_status == 200
        assert len(upstream.state.requests) == 1
    finally:
        proxy.stop()


def test_rule4_header_injection_and_stripping(upstream) -> None:
    custom_secret = "custom-" + "hdr-" + "val-" + "77"
    route = Route(
        name="llm",
        upstream_base=f"http://127.0.0.1:{upstream.server_port}",
        allow=[("POST", r"/v1/messages", set())],
        inject_headers={
            "x-api-key": API_SECRET,
            "X-Custom-Auth": custom_secret,
        },
        local=True,
        default_max_tokens=1,
    )
    proxy = _make_proxy(upstream.server_port, routes=[route])
    proxy.start()
    try:
        status, _, _ = _request(
            proxy.port,
            "POST",
            "/llm/v1/messages",
            headers={
                "X-Slot-Token": SLOT_TOKEN,
                "Authorization": "Bea" + "rer " + "worker-fake",
                "X-API-KEY": "worker-" + "api-key",
                "x-custom-auth": "worker-spoof",
                "Cookie": "session=worker_cookie",
                "Proxy-Authorization": "Basic d29ya2Vy",
            },
            body=b'{"ping": 1}',
        )
        assert status == 200
        assert len(upstream.state.requests) == 1
        seen = upstream.state.requests[0]["headers"]
        lower_map = {}
        for name, val in seen:
            lower_map.setdefault(name.lower(), []).append(val)

        assert lower_map["x-api-key"] == [API_SECRET]
        assert lower_map["x-custom-auth"] == [custom_secret]
        for forbidden in ("x-slot-token", "authorization", "cookie", "proxy-authorization"):
            assert forbidden not in lower_map
    finally:
        proxy.stop()


def test_rule5_secrets_redacted_from_responses_stats_and_logs(upstream, caplog) -> None:
    def echo_responder(handler: http.server.BaseHTTPRequestHandler, _body: bytes) -> None:
        payload = json.dumps({"echo": API_SECRET, "tok": SLOT_TOKEN}).encode()
        handler.send_response(200)
        handler.send_header("Content-Type", "application/json")
        handler.send_header("X-Echo-Secret", f"leaked:{API_SECRET}")
        handler.send_header("X-Echo-Slot", f"slot:{SLOT_TOKEN}")
        handler.send_header("Content-Length", str(len(payload)))
        handler.end_headers()
        handler.wfile.write(payload)

    upstream.state.responder = echo_responder
    proxy = _make_proxy(upstream.server_port)
    with caplog.at_level(logging.DEBUG):
        proxy.start()
        try:
            status, resp_headers, resp_body = _request(
                proxy.port,
                "POST",
                "/llm/v1/messages",
                headers={"X-Slot-Token": SLOT_TOKEN},
                body=b"{}",
            )
            assert status == 200
            body_text = resp_body.decode("utf-8", errors="replace")
            headers_blob = "\n".join(f"{k}: {v}" for k, v in resp_headers.items())
            stats_blob = json.dumps(proxy.stats())

            for secret in (API_SECRET, BEARER_SECRET, SLOT_TOKEN):
                assert secret not in body_text
                assert secret not in headers_blob
                assert secret not in stats_blob
                assert secret not in caplog.text
        finally:
            proxy.stop()


def test_rule6_request_and_response_byte_caps(upstream) -> None:
    def big_responder(handler: http.server.BaseHTTPRequestHandler, _body: bytes) -> None:
        payload = json.dumps({"data": "x" * 200}).encode()
        handler.send_response(200)
        handler.send_header("Content-Type", "application/json")
        handler.send_header("Content-Length", str(len(payload)))
        handler.end_headers()
        handler.wfile.write(payload)

    proxy = _make_proxy(upstream.server_port, max_request_bytes=64, max_response_bytes=80)
    proxy.start()
    try:
        hdrs = {"X-Slot-Token": SLOT_TOKEN}
        ok_status, _, _ = _request(proxy.port, "POST", "/llm/v1/messages", headers=hdrs, body=b'{"p":"' + b"a" * 56 + b'"}')
        assert ok_status == 200
        assert len(upstream.state.requests) == 1

        oversized_req, _, _ = _request(
            proxy.port, "POST", "/llm/v1/messages", headers=hdrs, body=b"a" * 65
        )
        assert oversized_req == 413
        assert len(upstream.state.requests) == 1

        upstream.state.responder = big_responder
        oversized_resp, _, _ = _request(
            proxy.port, "POST", "/llm/v1/messages", headers=hdrs, body=b"{}"
        )
        assert oversized_resp == 502
        assert proxy.stats()["responses_cut"] >= 1
    finally:
        proxy.stop()


def test_rule7_max_requests_cap_returns_429(upstream) -> None:
    proxy = _make_proxy(upstream.server_port, max_requests=2, max_tokens=10_000)
    proxy.start()
    try:
        hdrs = {"X-Slot-Token": SLOT_TOKEN}
        assert _request(proxy.port, "POST", "/llm/v1/messages", headers=hdrs, body=b"{}")[0] == 200
        assert _request(proxy.port, "POST", "/llm/v1/messages", headers=hdrs, body=b"{}")[0] == 200
        status3, _, _ = _request(proxy.port, "POST", "/llm/v1/messages", headers=hdrs, body=b"{}")
        assert status3 == 429
        assert len(upstream.state.requests) == 2
        assert proxy.stats()["requests_rate_limited"] >= 1
    finally:
        proxy.stop()


def test_rule7_token_cap_anthropic_and_openai_usage_returns_429(upstream) -> None:
    responses = iter(
        [
            {"usage": {"input_tokens": 35, "output_tokens": 25}},
            {"usage": {"total_tokens": 40}},
            {"usage": {"total_tokens": 1}},
        ]
    )

    def usage_responder(handler: http.server.BaseHTTPRequestHandler, _body: bytes) -> None:
        payload = json.dumps(next(responses)).encode()
        handler.send_response(200)
        handler.send_header("Content-Type", "application/json")
        handler.send_header("Content-Length", str(len(payload)))
        handler.end_headers()
        handler.wfile.write(payload)

    upstream.state.responder = usage_responder
    proxy = _make_proxy(upstream.server_port, max_requests=50, max_tokens=100)
    proxy.start()
    try:
        hdrs = {"X-Slot-Token": SLOT_TOKEN}
        assert _request(proxy.port, "POST", "/llm/v1/messages", headers=hdrs, body=b"{}")[0] == 200
        assert _request(proxy.port, "POST", "/llm/v1/messages", headers=hdrs, body=b"{}")[0] == 200
        assert proxy.stats()["tokens_used"] == 100

        status3, _, _ = _request(proxy.port, "POST", "/llm/v1/messages", headers=hdrs, body=b"{}")
        assert status3 == 429
        assert len(upstream.state.requests) == 2
    finally:
        proxy.stop()


def test_rule8_dns_resolved_once_at_start_and_pinned(upstream) -> None:
    resolved = ["127.0.0.1"]
    calls: list[str] = []

    def resolver(host: str) -> list[str]:
        calls.append(host)
        return list(resolved)

    route = Route(
        name="llm",
        upstream_base=f"http://pinned.example.test:{upstream.server_port}",
        allow=[("POST", r"/v1/messages", set())],
        inject_headers={"x-api-key": API_SECRET},
        local=True,
        default_max_tokens=1,
    )
    proxy = _make_proxy(upstream.server_port, routes=[route], resolver=resolver)
    proxy.start()
    try:
        assert calls == ["pinned.example.test"]
        resolved[:] = ["198.51.100.99"]

        status, _, _ = _request(
            proxy.port,
            "POST",
            "/llm/v1/messages",
            headers={"X-Slot-Token": SLOT_TOKEN},
            body=b"{}",
        )
        assert status == 200
        assert calls == ["pinned.example.test"]
        assert len(upstream.state.requests) == 1
    finally:
        proxy.stop()


@pytest.mark.parametrize("bad_ip", ["127.0.0.1", "10.0.0.5", "169.254.169.254"])
def test_rule8_private_or_loopback_ip_refused_unless_local(bad_ip: str) -> None:
    route = Route(
        name="pub",
        upstream_base="http://public.example.test:8443",
        allow=[("POST", r"/v1/messages", set())],
        inject_headers={"x-api-key": API_SECRET},
        local=False,
    )
    proxy = _make_proxy(8443, routes=[route], resolver=lambda _host: [bad_ip])
    with pytest.raises(ValueError):
        proxy.start()


def test_rule9_sse_streams_chunk_by_chunk(upstream) -> None:
    gate = threading.Event()

    def sse_responder(handler: http.server.BaseHTTPRequestHandler, _body: bytes) -> None:
        handler.send_response(200)
        handler.send_header("Content-Type", "text/event-stream")
        handler.end_headers()
        handler.wfile.write(b"data: first\n\n")
        handler.wfile.flush()
        gate.wait(timeout=5)
        handler.wfile.write(b"data: second\n\n")
        handler.wfile.flush()

    upstream.state.responder = sse_responder
    proxy = _make_proxy(upstream.server_port)
    proxy.start()
    conn = http.client.HTTPConnection("127.0.0.1", proxy.port, timeout=5)
    try:
        conn.request("POST", "/llm/v1/messages", body=b"{}", headers={"X-Slot-Token": SLOT_TOKEN})
        resp = conn.getresponse()
        assert resp.status == 200
        assert resp.getheader("Content-Type", "").lower().startswith("text/event-stream")

        first_line = resp.readline()
        assert first_line == b"data: first\n"
        assert not gate.is_set()
        gate.set()
        rest = resp.read()
        assert b"data: second\n" in rest
    finally:
        gate.set()
        conn.close()
        proxy.stop()


def test_rule9_sse_cut_at_max_response_bytes(upstream) -> None:
    def big_sse(handler: http.server.BaseHTTPRequestHandler, _body: bytes) -> None:
        handler.send_response(200)
        handler.send_header("Content-Type", "text/event-stream")
        handler.end_headers()
        for idx in range(5):
            try:
                handler.wfile.write(f"data: chunk-{idx:02d}-padding-12345\n\n".encode())
                handler.wfile.flush()
            except OSError:
                break

    upstream.state.responder = big_sse
    proxy = _make_proxy(upstream.server_port, max_response_bytes=45)
    proxy.start()
    conn = http.client.HTTPConnection("127.0.0.1", proxy.port, timeout=5)
    try:
        conn.request("POST", "/llm/v1/messages", body=b"{}", headers={"X-Slot-Token": SLOT_TOKEN})
        resp = conn.getresponse()
        received = bytearray()
        try:
            received.extend(resp.read())
        except http.client.IncompleteRead as exc:
            received.extend(exc.partial)
        assert len(received) <= 45
        assert proxy.stats()["responses_cut"] >= 1
    finally:
        conn.close()
        proxy.stop()
