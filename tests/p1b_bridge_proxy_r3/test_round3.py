"""Round-3 acceptance tests for subagent.bridge_proxy.BridgeProxy (LOCKED).

CONTRACT (adds to tests/p1b_bridge_proxy/CONTRACT.md; written by a non-builder).

Rule 1, encoded delimiters (Claude C1 / DeepSeek D1):
  - A request whose path contains a percent-encoded `?`, `#`, `;` or a control
    character (%00-%1f, %7f), in any hex case, is refused with a 4xx status and
    never reaches the upstream. This is checked after decoding.
  - A double-encoded `%253f` must never become `?` in the forwarded path: it is
    either refused (4xx, no upstream call) or forwarded still encoded.
  - Query parameters still pass only through the query-key allowlist.

Rule 2, token cap is reserved before forwarding (DeepSeek D2, owner decision):
  - New optional keyword `Route(..., default_max_tokens: int | None = None)`.
    The tests below use it by that name.
  - Declared spend = integer `max_tokens` in the JSON request body; if absent,
    the route's `default_max_tokens`; if neither, the request is refused (4xx).
    A declared value that is not a non-negative int (str, float, bool, negative)
    is refused (4xx).
  - A request is forwarded only if declared <= max_tokens - already
    reserved/used. Otherwise 4xx and no upstream call. The check and the
    reservation are one atomic step across concurrent requests.
  - `stats()["tokens_used"]` is reserved-plus-actual. After the response the
    reservation is reconciled to the actual usage the upstream reported (the
    larger or smaller number replaces the reservation). If the response carries
    no usage, the reservation stands.
  - A 502 for an oversize response still counts the reservation, and so does a
    5xx from an upstream that dropped the connection (reservation is not refunded).
  - Token-bearing tests use POST with a JSON body.
"""

from __future__ import annotations

import contextlib
import http.client
import http.server
import json
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

import pytest

from subagent.bridge_proxy import BridgeProxy, Route

SLOT_TOKEN = "slot-" + "tok-" + "r3-" + "001"
API_SECRET = "api-" + "key-" + "fake-" + "r3r3"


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
        reply(self, {"ok": True})

    do_GET = do_POST = do_DELETE = _h


def reply(h: http.server.BaseHTTPRequestHandler, obj: Any, status: int = 200) -> None:
    data = json.dumps(obj).encode()
    h.send_response(status)
    h.send_header("Content-Type", "application/json")
    h.send_header("Content-Length", str(len(data)))
    h.end_headers()
    h.wfile.write(data)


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

    def _make(allow, *, max_tokens=10_000, max_requests=1000, route_kw=None, **kw):
        route = Route(
            name="llm",
            upstream_base=f"http://127.0.0.1:{upstream.server_address[1]}/v1",
            allow=allow,
            inject_headers={"x-api-key": API_SECRET},
            local=True,
            **(route_kw or {}),
        )
        p = BridgeProxy(
            [route],
            slot_token=SLOT_TOKEN,
            allowed_sources=["127.0.0.1/32"],
            max_request_bytes=100_000,
            max_response_bytes=kw.pop("max_response_bytes", 100_000),
            max_requests=max_requests,
            max_tokens=max_tokens,
            **kw,
        )
        p.start()
        proxies.append(p)
        return p

    yield _make
    for p in proxies:
        with contextlib.suppress(Exception):
            p.stop()


def call(proxy: BridgeProxy, path: str, method="POST", body: bytes | None = b'{"max_tokens":1}'):
    conn = http.client.HTTPConnection("127.0.0.1", proxy.port, timeout=15)
    try:
        conn.request(method, path, body=body, headers={"X-Slot-Token": SLOT_TOKEN})
        r = conn.getresponse()
        return r.status, r.read()
    finally:
        conn.close()


def jbody(**kw: Any) -> bytes:
    return json.dumps(kw).encode()


# ---------------------------------------------------------------- Rule 1

FILES = [("POST", r"/files/.+", {"beta"})]
ENCODED = [
    "%3f", "%3F", "%23", "%3b", "%3B", "%00", "%0d%0a", "%0D%0A", "%0a", "%09", "%1f", "%7f",
]


@pytest.mark.parametrize("enc", ENCODED)
def test_encoded_delimiter_refused_and_not_forwarded(make_proxy, upstream, enc):
    p = make_proxy(FILES)
    status, _ = call(p, f"/llm/files/x{enc}admin=1")
    assert 400 <= status < 500, status
    assert upstream.state.requests == []


@pytest.mark.parametrize("enc", ["%3f", "%3F", "%23", "%3b"])
def test_encoded_delimiter_in_middle_segment_refused(make_proxy, upstream, enc):
    p = make_proxy(FILES)
    status, _ = call(p, f"/llm/files/a{enc}b/c")
    assert 400 <= status < 500, status
    assert upstream.state.requests == []


@pytest.mark.parametrize("enc", ["%253f", "%253F", "%2523", "%253b"])
def test_double_encoded_never_becomes_delimiter(make_proxy, upstream, enc):
    p = make_proxy(FILES)
    status, _ = call(p, f"/llm/files/x{enc}admin=1")
    if upstream.state.requests:
        path = upstream.state.requests[0]["path"]
        assert "?" not in path and "#" not in path and ";" not in path, path
        assert enc.lower() in path.lower()
    else:
        assert 400 <= status < 500, status


def test_query_allowlist_still_enforced(make_proxy, upstream):
    p = make_proxy(FILES)
    status, _ = call(p, "/llm/files/x?beta=1")
    assert status == 200
    assert upstream.state.requests[0]["path"] == "/v1/files/x?beta=1"
    status, _ = call(p, "/llm/files/x?beta=1&admin=1")
    assert status == 403
    status, _ = call(p, "/llm/files/x?admin=1")
    assert status == 403
    assert len(upstream.state.requests) == 1


def test_plain_encoded_path_without_delimiters_still_works(make_proxy, upstream):
    p = make_proxy(FILES)
    status, _ = call(p, "/llm/files/a%2Db_c")
    # %2d is '-': harmless; either forwarded literally or normalised, not refused for 5xx
    assert status < 500
    assert not any("?" in r["path"] for r in upstream.state.requests)


# ---------------------------------------------------------------- Rule 2

MSG = [("POST", r"/messages", set())]


def usage_responder(tokens: int | None, delay: float = 0.0):
    def _r(h, body):
        if delay:
            time.sleep(delay)
        reply(h, {"ok": True} if tokens is None else {"usage": {"total_tokens": tokens}})

    return _r


def test_over_budget_declared_refused_without_upstream_call(make_proxy, upstream):
    p = make_proxy(MSG, max_tokens=100)
    status, _ = call(p, "/llm/messages", body=jbody(max_tokens=101))
    assert 400 <= status < 500, status
    assert upstream.state.requests == []
    assert p.stats()["tokens_used"] == 0


def test_exact_fit_declared_is_forwarded(make_proxy, upstream):
    p = make_proxy(MSG, max_tokens=100)
    status, _ = call(p, "/llm/messages", body=jbody(max_tokens=100))
    assert status == 200
    assert len(upstream.state.requests) == 1


def test_missing_max_tokens_without_default_refused(make_proxy, upstream):
    p = make_proxy(MSG, max_tokens=100)
    status, _ = call(p, "/llm/messages", body=b"{}")
    assert 400 <= status < 500, status
    status, _ = call(p, "/llm/messages", body=b"not json")
    assert 400 <= status < 500, status
    assert upstream.state.requests == []


@pytest.mark.parametrize("bad", ['"10"', "1.5", "true", "-5", "null", "[10]"])
def test_invalid_declared_max_tokens_refused(make_proxy, upstream, bad):
    p = make_proxy(MSG, max_tokens=100)
    status, _ = call(p, "/llm/messages", body=b'{"max_tokens":' + bad.encode() + b"}")
    assert 400 <= status < 500, status
    assert upstream.state.requests == []


def test_route_default_used_when_absent(make_proxy, upstream):
    upstream.state.responder = usage_responder(None)
    p = make_proxy(MSG, max_tokens=100, route_kw={"default_max_tokens": 40})
    status, _ = call(p, "/llm/messages", body=b"{}")
    assert status == 200
    assert p.stats()["tokens_used"] == 40  # no usage reported: reservation stands


def test_route_default_over_budget_refused(make_proxy, upstream):
    p = make_proxy(MSG, max_tokens=100, route_kw={"default_max_tokens": 500})
    status, _ = call(p, "/llm/messages", body=b"{}")
    assert 400 <= status < 500, status
    assert upstream.state.requests == []


def test_declared_body_value_wins_over_route_default(make_proxy, upstream):
    upstream.state.responder = usage_responder(None)
    p = make_proxy(MSG, max_tokens=100, route_kw={"default_max_tokens": 10})
    status, _ = call(p, "/llm/messages", body=jbody(max_tokens=70))
    assert status == 200
    assert p.stats()["tokens_used"] == 70


def test_reservation_reconciled_down_to_actual_usage(make_proxy, upstream):
    upstream.state.responder = usage_responder(10)
    p = make_proxy(MSG, max_tokens=100)
    assert call(p, "/llm/messages", body=jbody(max_tokens=60))[0] == 200
    assert p.stats()["tokens_used"] == 10
    # 10 used + 60 declared fits; would not if the 60 reservation had stuck.
    assert call(p, "/llm/messages", body=jbody(max_tokens=60))[0] == 200
    assert p.stats()["tokens_used"] == 20


def test_reconciled_up_when_actual_exceeds_declared(make_proxy, upstream):
    upstream.state.responder = usage_responder(90)
    p = make_proxy(MSG, max_tokens=100)
    assert call(p, "/llm/messages", body=jbody(max_tokens=10))[0] == 200
    assert p.stats()["tokens_used"] == 90
    status, _ = call(p, "/llm/messages", body=jbody(max_tokens=20))
    assert 400 <= status < 500, status
    assert len(upstream.state.requests) == 1


def test_oversize_response_502_still_counts_reservation(make_proxy, upstream):
    def big(h, body):
        reply(h, {"pad": "x" * 5000, "usage": {"total_tokens": 5}})

    upstream.state.responder = big
    p = make_proxy(MSG, max_tokens=100, max_response_bytes=200)
    status, _ = call(p, "/llm/messages", body=jbody(max_tokens=40))
    assert status == 502
    assert p.stats()["tokens_used"] >= 40
    status, _ = call(p, "/llm/messages", body=jbody(max_tokens=61))
    assert 400 <= status < 500, status
    assert len(upstream.state.requests) == 1


def test_upstream_failure_keeps_reservation_counted(make_proxy, upstream):
    def boom(h, body):
        h.connection.close()

    upstream.state.responder = boom
    p = make_proxy(MSG, max_tokens=100)
    status, _ = call(p, "/llm/messages", body=jbody(max_tokens=60))
    assert status >= 500
    status, _ = call(p, "/llm/messages", body=jbody(max_tokens=60))
    assert 400 <= status < 500, status
    assert len(upstream.state.requests) == 1


def test_concurrent_first_requests_cannot_exceed_cap(make_proxy, upstream):
    upstream.state.responder = usage_responder(30, delay=0.6)
    p = make_proxy(MSG, max_tokens=100)
    results: list[int] = []
    rlock = threading.Lock()
    start = threading.Barrier(12)

    def go():
        start.wait()
        s, _ = call(p, "/llm/messages", body=jbody(max_tokens=30))
        with rlock:
            results.append(s)

    threads = [threading.Thread(target=go) for _ in range(12)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=30)
    assert len(results) == 12
    ok = [s for s in results if s == 200]
    assert len(ok) <= 3, results
    assert len(upstream.state.requests) <= 3
    assert all(400 <= s < 500 for s in results if s != 200), results
    assert p.stats()["tokens_used"] <= 100
