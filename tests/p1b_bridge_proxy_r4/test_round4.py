"""Round-4 compensating checks for subagent.bridge_proxy.BridgeProxy (LOCKED).

CONTRACT (adds to p1b_bridge_proxy/CONTRACT.md and p1b_bridge_proxy_r3; written by a
non-builder after the r3 test change request). Uses `Route(..., default_max_tokens=...)`.

a. A refused request reserves nothing: `stats()["tokens_used"]` and the upstream
   call count are unchanged after a 403 (allowlist), 404 (no such route), 413
   (byte cap), 429 (request cap, token cap) and a 4xx for an encoded delimiter,
   even when the refused request declared a large `max_tokens`.
b. A response with no usage, invalid usage, a non-JSON body, or an SSE stream
   without usage leaves the reservation standing (not refunded to 0).
c. A request body that is empty, not JSON, or not valid UTF-8 counts as
   "max_tokens absent": it uses the route default, and is refused (4xx, no
   upstream call) when the route has none. This holds for bodyless GET too: the
   rule applies to every forwarded request regardless of method.
d. Check order: unknown route (404), allowlist (403) and byte caps (413) are
   decided before tokens are reserved, so they win over a token refusal; the
   exact status codes below are pinned for that reason.
"""

from __future__ import annotations

import contextlib
import http.client
import http.server
import json
import threading
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

import pytest

from subagent.bridge_proxy import BridgeProxy, Route

SLOT_TOKEN = "slot-" + "tok-" + "r4-" + "001"
API_SECRET = "api-" + "key-" + "fake-" + "r4r4"
CAP = 100
MAX_REQ_BYTES = 2000


@dataclass
class UpState:
    requests: list[dict[str, Any]] = field(default_factory=list)
    responder: Callable[[http.server.BaseHTTPRequestHandler, bytes], None] | None = None
    lock: threading.Lock = field(default_factory=threading.Lock)


class _Srv(http.server.ThreadingHTTPServer):
    allow_reuse_address = True
    daemon_threads = True

    def __init__(self, state: UpState) -> None:
        self.state = state
        super().__init__(("127.0.0.1", 0), _H)


class _H(http.server.BaseHTTPRequestHandler):
    def log_message(self, format: str, *args: object) -> None:
        return

    def _h(self) -> None:
        n = int(self.headers.get("Content-Length", "0") or "0")
        body = self.rfile.read(n) if n > 0 else b""
        st = self.server.state  # type: ignore[attr-defined]
        with st.lock:
            st.requests.append({"method": self.command, "path": self.path, "body": body})
        if st.responder is not None:
            st.responder(self, body)
            return
        send(self, json.dumps({"ok": True}).encode())

    do_GET = do_POST = do_DELETE = _h


def send(h: http.server.BaseHTTPRequestHandler, data: bytes, ctype="application/json") -> None:
    h.send_response(200)
    h.send_header("Content-Type", ctype)
    h.send_header("Content-Length", str(len(data)))
    h.end_headers()
    h.wfile.write(data)


def json_reply(obj: Any) -> Callable[..., None]:
    return lambda h, body: send(h, json.dumps(obj).encode())


@pytest.fixture()
def upstream():
    state = UpState()
    srv = _Srv(state)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        yield srv
    finally:
        srv.shutdown()
        srv.server_close()


@pytest.fixture()
def make_proxy(upstream):
    proxies: list[BridgeProxy] = []

    def _make(*, default=None, max_tokens=CAP, max_requests=1000):
        route = Route(
            name="llm",
            upstream_base=f"http://127.0.0.1:{upstream.server_address[1]}/v1",
            allow=[("POST", r"/messages", set()), ("GET", r"/models", set()),
                   ("POST", r"/files/.+", {"beta"})],
            inject_headers={"x-api-key": API_SECRET},
            local=True,
            **({} if default is None else {"default_max_tokens": default}),
        )
        p = BridgeProxy(
            [route],
            slot_token=SLOT_TOKEN,
            allowed_sources=["127.0.0.1/32"],
            max_request_bytes=MAX_REQ_BYTES,
            max_response_bytes=100_000,
            max_requests=max_requests,
            max_tokens=max_tokens,
        )
        p.start()
        proxies.append(p)
        return p

    yield _make
    for p in proxies:
        with contextlib.suppress(Exception):
            p.stop()


def call(proxy, path, method="POST", body: bytes | None = b'{"max_tokens":30}'):
    conn = http.client.HTTPConnection("127.0.0.1", proxy.port, timeout=15)
    try:
        conn.request(method, path, body=body, headers={"X-Slot-Token": SLOT_TOKEN})
        r = conn.getresponse()
        return r.status, r.read()
    finally:
        conn.close()


def mark(**kw: Any) -> bytes:
    return json.dumps(kw).encode()


def seeded(make_proxy, upstream, **kw):
    """Proxy with tokens_used == 10 and one upstream call already made."""
    upstream.state.responder = json_reply({"usage": {"total_tokens": 10}})
    p = make_proxy(**kw)
    assert call(p, "/llm/messages", body=mark(max_tokens=10))[0] == 200
    assert p.stats()["tokens_used"] == 10
    upstream.state.responder = None
    return p


# ------------------------------------------------------------------ a

def _unchanged(p, upstream, before_calls):
    assert p.stats()["tokens_used"] == 10
    assert len(upstream.state.requests) == before_calls


def test_a_403_allowlist_reserves_nothing(make_proxy, upstream):
    p = seeded(make_proxy, upstream, default=5)
    for method, path in [("POST", "/llm/admin"), ("DELETE", "/llm/messages"),
                         ("POST", "/llm/messages?extra=1"), ("GET", "/llm/messages")]:
        assert call(p, path, method=method, body=mark(max_tokens=30))[0] == 403
    _unchanged(p, upstream, 1)


def test_a_404_no_route_reserves_nothing(make_proxy, upstream):
    p = seeded(make_proxy, upstream, default=5)
    assert call(p, "/nope/messages", body=mark(max_tokens=30))[0] in (404, 405)
    _unchanged(p, upstream, 1)


def test_a_413_byte_cap_reserves_nothing(make_proxy, upstream):
    p = seeded(make_proxy, upstream, default=5)
    big = json.dumps({"max_tokens": 30, "pad": "x" * (MAX_REQ_BYTES + 50)}).encode()
    assert call(p, "/llm/messages", body=big)[0] == 413
    _unchanged(p, upstream, 1)


def test_a_429_request_cap_reserves_nothing(make_proxy, upstream):
    p = seeded(make_proxy, upstream, default=5, max_requests=1)
    assert call(p, "/llm/messages", body=mark(max_tokens=30))[0] == 429
    _unchanged(p, upstream, 1)


def test_a_429_token_cap_reserves_nothing(make_proxy, upstream):
    p = seeded(make_proxy, upstream, default=5)
    assert call(p, "/llm/messages", body=mark(max_tokens=CAP))[0] == 429
    _unchanged(p, upstream, 1)
    # the budget is intact: exactly the remaining 90 still fits
    assert call(p, "/llm/messages", body=mark(max_tokens=90))[0] == 200


@pytest.mark.parametrize("enc", ["%3f", "%23", "%3b", "%00", "%0d%0a"])
def test_a_encoded_delimiter_4xx_reserves_nothing(make_proxy, upstream, enc):
    p = seeded(make_proxy, upstream, default=5)
    status, _ = call(p, f"/llm/files/x{enc}y", body=mark(max_tokens=30))
    assert 400 <= status < 500, status
    _unchanged(p, upstream, 1)


# ------------------------------------------------------------------ b

RESPONSES = {
    "no_usage": lambda h, body: send(h, b'{"ok":true}'),
    "negative_usage": json_reply({"usage": {"total_tokens": -5}}),
    "string_usage": json_reply({"usage": {"total_tokens": "7"}}),
    "huge_usage": json_reply({"usage": {"total_tokens": 10**10}}),
    "non_json": lambda h, body: send(h, b"hello", "text/plain"),
    "sse_no_usage": lambda h, body: send(h, b'data: {"x":1}\n\ndata: [DONE]\n\n', "text/event-stream"),
}


@pytest.mark.parametrize("kind", list(RESPONSES))
def test_b_reservation_stands_without_valid_usage(make_proxy, upstream, kind):
    upstream.state.responder = RESPONSES[kind]
    p = make_proxy()
    assert call(p, "/llm/messages", body=mark(max_tokens=40))[0] == 200
    assert p.stats()["tokens_used"] == 40
    assert call(p, "/llm/messages", body=mark(max_tokens=40))[0] == 200
    assert p.stats()["tokens_used"] == 80
    status, _ = call(p, "/llm/messages", body=mark(max_tokens=30))
    assert status == 429
    assert len(upstream.state.requests) == 2


# ------------------------------------------------------------------ c

BAD_BODIES = [b"", b"not json", b"\xff\xfe\x00"]


@pytest.mark.parametrize("body", [b""])
def test_c_empty_body_uses_route_default(make_proxy, upstream, body):
    upstream.state.responder = RESPONSES["no_usage"]
    p = make_proxy(default=20)
    assert call(p, "/llm/messages", body=body)[0] == 200
    assert p.stats()["tokens_used"] == 20


@pytest.mark.parametrize("body", [b"not json", b"\xff\xfe\x00"])
def test_c_nonempty_unparseable_body_refused_even_with_default(make_proxy, upstream, body):
    p = make_proxy(default=20)
    status, _ = call(p, "/llm/messages", body=body)
    assert 400 <= status < 500, status
    assert upstream.state.requests == []
    assert p.stats()["tokens_used"] == 0


@pytest.mark.parametrize("body", BAD_BODIES)
def test_c_unparseable_body_refused_without_default(make_proxy, upstream, body):
    p = make_proxy()
    status, _ = call(p, "/llm/messages", body=body)
    assert 400 <= status < 500, status
    assert upstream.state.requests == []
    assert p.stats()["tokens_used"] == 0


def test_c_bodyless_get_uses_route_default(make_proxy, upstream):
    upstream.state.responder = RESPONSES["no_usage"]
    p = make_proxy(default=7)
    assert call(p, "/llm/models", method="GET", body=None)[0] == 200
    assert p.stats()["tokens_used"] == 7


def test_c_bodyless_get_refused_without_default(make_proxy, upstream):
    p = make_proxy()
    status, _ = call(p, "/llm/models", method="GET", body=None)
    assert 400 <= status < 500, status
    assert upstream.state.requests == []


# ------------------------------------------------------------------ d

def test_d_allowlist_beats_token_refusal(make_proxy, upstream):
    p = make_proxy()  # no default: a token refusal would be 4xx, but not 403
    assert call(p, "/llm/admin", body=b"")[0] == 403
    assert call(p, "/llm/messages?extra=1", body=b"")[0] == 403
    assert call(p, "/llm/admin", body=mark(max_tokens=10**6))[0] == 403


def test_d_unknown_route_beats_token_refusal(make_proxy, upstream):
    p = make_proxy()
    assert call(p, "/nope/messages", body=b"")[0] in (404, 405)


def test_d_byte_cap_beats_token_refusal(make_proxy, upstream):
    p = make_proxy()  # no default, body not JSON and oversize: must be 413, not a token 4xx
    assert call(p, "/llm/messages", body=b"x" * (MAX_REQ_BYTES + 50))[0] == 413
    big = json.dumps({"max_tokens": 10**6, "pad": "x" * MAX_REQ_BYTES}).encode()
    assert call(p, "/llm/messages", body=big)[0] == 413
    assert upstream.state.requests == []
    assert p.stats()["tokens_used"] == 0
