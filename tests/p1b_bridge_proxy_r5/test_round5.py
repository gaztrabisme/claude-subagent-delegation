"""Round-5 acceptance tests for subagent.bridge_proxy.BridgeProxy (LOCKED).

CONTRACT, one rule: "The proxy forwards only a request body it fully understands,
and reserves for the output the upstream can bill." Every route is metered.

1. Request `Content-Encoding` other than `identity` (any case, any list that
   contains a non-identity coding) is refused 4xx; nothing reaches the upstream.
2. A NON-empty request body must be strict UTF-8 JSON with no BOM, and a JSON
   object. It is refused 4xx (nothing forwarded, nothing reserved) if it has:
   invalid UTF-8 or UTF-16, a BOM, trailing bytes, duplicate object keys at any
   depth, NaN / Infinity / -Infinity, an integer literal with absolute value
   above 2**64, or a top-level value that is not an object. An EMPTY body, and a
   bodyless GET, still use the route default (r4 behaviour).
3. The forwarded body is the parsed object re-serialised as
   `json.dumps(obj, separators=(",", ":"), ensure_ascii=False).encode("utf-8")`
   (key order kept), never the raw bytes. An empty body stays empty.
4. Declared output = the maximum over the cap fields present among `max_tokens`,
   `max_completion_tokens`, `max_output_tokens`, `generationConfig.maxOutputTokens`,
   each validated as in r3 (non-negative int, not bool/float/str/null; otherwise
   4xx). If `n` (or `generationConfig.candidateCount`) is an int greater than 1 the
   declared output is multiplied by it. With none of the cap fields the route
   default is used; with no default the request is refused (r3).
The reservation is the declared output only (as pinned by r3/r4); input tokens are
not reserved (residual, bounded by max_request_bytes and max_requests).
Status codes: 4xx for rules 1, 2 and invalid fields of rule 4; 429 for a budget refusal.
"""

from __future__ import annotations

import contextlib
import gzip
import http.client
import http.server
import json
import threading
from dataclasses import dataclass, field
from typing import Any

import pytest

from subagent.bridge_proxy import BridgeProxy, Route

SLOT_TOKEN = "slot-" + "tok-" + "r5-" + "001"
API_SECRET = "api-" + "key-" + "fake-" + "r5r5"


@dataclass
class UpState:
    requests: list[dict[str, Any]] = field(default_factory=list)
    responder: Any = None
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
            st.requests.append(
                {"method": self.command, "path": self.path, "body": body,
                 "headers": list(self.headers.items())}
            )
        if st.responder is not None:
            st.responder(self, body)
            return
        send(self, b'{"ok":true}')

    do_GET = do_POST = _h


def send(h: http.server.BaseHTTPRequestHandler, data: bytes, ctype="application/json") -> None:
    h.send_response(200)
    h.send_header("Content-Type", ctype)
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

    def _make(*, default=None, max_tokens=100_000, max_request_bytes=20_000):
        route = Route(
            name="llm",
            upstream_base=f"http://127.0.0.1:{upstream.server_address[1]}/v1",
            allow=[("POST", r"/messages", set()), ("GET", r"/models", set())],
            inject_headers={"x-api-key": API_SECRET},
            local=True,
            **({} if default is None else {"default_max_tokens": default}),
        )
        p = BridgeProxy(
            [route],
            slot_token=SLOT_TOKEN,
            allowed_sources=["127.0.0.1/32"],
            max_request_bytes=max_request_bytes,
            max_response_bytes=100_000,
            max_requests=1000,
            max_tokens=max_tokens,
        )
        p.start()
        proxies.append(p)
        return p

    yield _make
    for p in proxies:
        with contextlib.suppress(Exception):
            p.stop()


def call(proxy, body: bytes | None, *, method="POST", path="/llm/messages", headers=None):
    h = {"X-Slot-Token": SLOT_TOKEN}
    h.update(headers or {})
    conn = http.client.HTTPConnection("127.0.0.1", proxy.port, timeout=15)
    try:
        conn.request(method, path, body=body, headers=h)
        r = conn.getresponse()
        return r.status, r.read()
    finally:
        conn.close()


def canon(obj: Any) -> bytes:
    return json.dumps(obj, separators=(",", ":"), ensure_ascii=False).encode("utf-8")


def pretty(obj: Any) -> bytes:
    return json.dumps(obj, indent=2).encode()  # whitespace differs from canon on purpose


def refused(p, upstream, status):
    assert 400 <= status < 500, status
    assert upstream.state.requests == []
    assert p.stats()["tokens_used"] == 0


# ---------------------------------------------------------------- rule 1

@pytest.mark.parametrize("enc", ["gzip", "GZIP", "deflate", "br", "identity, gzip", "x-foo"])
def test_r1_request_content_encoding_refused(make_proxy, upstream, enc):
    p = make_proxy(default=10)
    body = gzip.compress(canon({"max_tokens": 5}))
    status, _ = call(p, body, headers={"Content-Encoding": enc})
    refused(p, upstream, status)


@pytest.mark.parametrize("enc", ["identity", "Identity"])
def test_r1_identity_encoding_allowed(make_proxy, upstream, enc):
    p = make_proxy(default=10)
    status, _ = call(p, canon({"max_tokens": 5}), headers={"Content-Encoding": enc})
    assert status == 200
    assert len(upstream.state.requests) == 1


# ---------------------------------------------------------------- rule 2

def _obj(extra: bytes = b"") -> bytes:
    return b'{"max_tokens":5' + extra + b"}"


BAD_BODIES = {
    "bom": b"\xef\xbb\xbf" + canon({"max_tokens": 5}),
    "utf16": json.dumps({"max_tokens": 5}).encode("utf-16"),
    "bad_utf8": b'{"max_tokens":5,"x":"\xff"}',
    "not_json": b"not json",
    "trailing": canon({"max_tokens": 5}) + b" x",
    "dup_key": b'{"max_tokens":1,"max_tokens":9999}',
    "dup_nested": b'{"max_tokens":5,"o":{"a":1,"a":2}}',
    "nan": _obj(b',"x":NaN'),
    "infinity": _obj(b',"x":Infinity'),
    "neg_infinity": _obj(b',"x":-Infinity'),
    "huge_int_4400": _obj(b',"x":' + b"9" * 4400),
    "huge_int_1e30": _obj(b',"x":1' + b"0" * 30),
    "list": b"[1,2,3]",
    "string": b'"max_tokens"',
    "number": b"5",
    "null": b"null",
}


@pytest.mark.parametrize("name", list(BAD_BODIES))
def test_r2_bad_nonempty_body_refused_even_with_default(make_proxy, upstream, name):
    p = make_proxy(default=10)
    status, _ = call(p, BAD_BODIES[name])
    refused(p, upstream, status)


@pytest.mark.parametrize("name", ["bom", "dup_key", "huge_int_4400", "list"])
def test_r2_bad_nonempty_body_refused_without_default(make_proxy, upstream, name):
    p = make_proxy()
    status, _ = call(p, BAD_BODIES[name])
    refused(p, upstream, status)


def test_r2_empty_body_and_get_still_use_default(make_proxy, upstream):
    p = make_proxy(default=7)
    assert call(p, b"")[0] == 200
    assert p.stats()["tokens_used"] == 7
    assert call(p, None, method="GET", path="/llm/models")[0] == 200
    assert p.stats()["tokens_used"] == 14


def test_r2_object_without_cap_fields_uses_default(make_proxy, upstream):
    p = make_proxy(default=9)
    body = canon({"model": "m"})
    assert call(p, body)[0] == 200
    assert p.stats()["tokens_used"] == 9


def test_r2_reasonable_values_pass(make_proxy, upstream):
    p = make_proxy()
    body = pretty({"max_tokens": 10**9, "seed": 12345678901234, "t": 0.5, "u": "é"})
    status, _ = call(p, body)
    assert status in (200, 429)  # 10**9 may exceed the budget; it must not be a parse refusal
    p2 = make_proxy()
    assert call(p2, pretty({"max_tokens": 5, "seed": 12345678901234, "t": 0.5, "u": "é"}))[0] == 200


# ---------------------------------------------------------------- rule 3

def test_r3_forwarded_body_is_reserialised(make_proxy, upstream):
    p = make_proxy()
    obj = {"max_tokens": 5, "messages": [{"role": "user", "content": "héllo 世"}],
           "meta": {"z": 1, "a": [1, 2, {"k": None}]}}
    assert call(p, pretty(obj))[0] == 200
    assert upstream.state.requests[0]["body"] == canon(obj)
    cl = {k.lower(): v for k, v in upstream.state.requests[0]["headers"]}["content-length"]
    assert int(cl) == len(canon(obj))


def test_r3_empty_body_stays_empty(make_proxy, upstream):
    p = make_proxy(default=3)
    assert call(p, b"")[0] == 200
    assert upstream.state.requests[0]["body"] == b""


# ---------------------------------------------------------------- rule 4

CAP_FIELDS = {
    "max_tokens": lambda v: {"max_tokens": v},
    "max_completion_tokens": lambda v: {"max_completion_tokens": v},
    "max_output_tokens": lambda v: {"max_output_tokens": v},
    "gemini": lambda v: {"generationConfig": {"maxOutputTokens": v}},
}


@pytest.mark.parametrize("fld", list(CAP_FIELDS))
def test_r4_each_cap_field_is_reserved(make_proxy, upstream, fld):
    p = make_proxy(default=1)
    obj = CAP_FIELDS[fld](50)
    assert call(p, pretty(obj))[0] == 200
    assert p.stats()["tokens_used"] == 50


@pytest.mark.parametrize("fld", list(CAP_FIELDS))
@pytest.mark.parametrize("bad", ['"10"', "1.5", "true", "-5", "null"])
def test_r4_invalid_cap_field_refused(make_proxy, upstream, fld, bad):
    p = make_proxy(default=1)
    obj = CAP_FIELDS[fld](0)
    raw = canon(obj).decode().replace(":0", ":" + bad)
    status, _ = call(p, raw.encode())
    refused(p, upstream, status)


def test_r4_maximum_over_present_fields(make_proxy, upstream):
    p = make_proxy(default=1)
    obj = {"max_tokens": 1, "max_completion_tokens": 50, "max_output_tokens": 20,
           "generationConfig": {"maxOutputTokens": 30}}
    assert call(p, pretty(obj))[0] == 200
    assert p.stats()["tokens_used"] == 50


def test_r4_small_max_tokens_cannot_hide_large_other_field(make_proxy, upstream):
    p = make_proxy(max_tokens=100)
    status, _ = call(p, pretty({"max_tokens": 1, "max_completion_tokens": 1_000_000}))
    assert status == 429
    assert upstream.state.requests == []
    assert p.stats()["tokens_used"] == 0


def test_r4_n_multiplies_declared_output(make_proxy, upstream):
    p = make_proxy(default=1)
    obj = {"max_tokens": 10, "n": 3}
    assert call(p, pretty(obj))[0] == 200
    assert p.stats()["tokens_used"] == 30


def test_r4_candidate_count_multiplies(make_proxy, upstream):
    p = make_proxy(default=1)
    obj = {"generationConfig": {"maxOutputTokens": 10, "candidateCount": 4}}
    assert call(p, pretty(obj))[0] == 200
    assert p.stats()["tokens_used"] == 40


def test_r4_n_one_does_not_multiply(make_proxy, upstream):
    p = make_proxy(default=1)
    obj = {"max_tokens": 10, "n": 1}
    assert call(p, pretty(obj))[0] == 200
    assert p.stats()["tokens_used"] == 10


def test_r4_n_pushes_over_budget_refused(make_proxy, upstream):
    p = make_proxy(max_tokens=100)
    status, _ = call(p, pretty({"max_tokens": 60, "n": 2}))
    assert status == 429
    assert upstream.state.requests == []
    status, _ = call(p, pretty({"max_tokens": 1, "n": 10**9}))
    assert status == 429
    assert p.stats()["tokens_used"] == 0
