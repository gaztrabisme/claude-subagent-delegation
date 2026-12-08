"""P4a pin 3: the real key never reaches the worker in a body, a header or SSE (SPEC.md section 3)."""

from __future__ import annotations

import json

import pytest

from .conftest import (
    API_KEY_HEADER,
    FAKE_GEMINI_KEY,
    SLOT,
    gemini_event,
    gemini_route,
    json_responder,
    make_proxy,
    send,
    sse_responder,
)

KEY = FAKE_GEMINI_KEY.encode()
AUTH = [(API_KEY_HEADER, SLOT)]


def _proxy(proxies, upstream):
    proxy = make_proxy([gemini_route(upstream)])
    proxies.append(proxy)
    return proxy


def _clean(headers, body: bytes) -> None:
    assert KEY not in body
    assert SLOT.encode() not in body
    for name, value in headers:
        assert FAKE_GEMINI_KEY not in name and FAKE_GEMINI_KEY not in value
        assert SLOT not in value


@pytest.mark.parametrize("status", [200, 400, 403])
def test_key_echoed_in_a_json_body_is_redacted(proxies, upstream, status):
    payload = json.dumps({"error": {"code": status, "message": f"API key {FAKE_GEMINI_KEY} rejected"}}).encode()
    upstream.state.responder = json_responder(payload, status=status,
                                              extra_headers={"x-echo": FAKE_GEMINI_KEY})
    proxy = _proxy(proxies, upstream)
    got, headers, body = send(proxy.port, headers=AUTH)
    assert got == status
    assert len(upstream.state.seen) == 1
    _clean(headers, body)
    assert b"rejected" in body


def _key_event(prefix: bytes = b"") -> bytes:
    event = {"candidates": [{"content": {"parts": [{"text": "k=" + FAKE_GEMINI_KEY}]}}]}
    return prefix + b"data: " + json.dumps(event, separators=(",", ":")).encode() + b"\r\n\r\n"


def _split(data: bytes, cut: int) -> list[bytes]:
    return [data[:cut], data[cut:]]


def test_key_whole_in_one_sse_chunk_is_redacted(proxies, upstream):
    upstream.state.responder = sse_responder([gemini_event(9150), _key_event(), gemini_event(9160)],
                                             extra_headers={"x-echo": FAKE_GEMINI_KEY})
    proxy = _proxy(proxies, upstream)
    status, headers, body = send(proxy.port, headers=AUTH)
    assert status == 200
    _clean(headers, body)
    assert body.count(b"data: ") == 3


@pytest.mark.parametrize("chunked", [False, True], ids=["close-delimited", "http-chunked"])
@pytest.mark.parametrize("where", [1, 5, len(FAKE_GEMINI_KEY) // 2, len(FAKE_GEMINI_KEY) - 1])
def test_key_split_across_sse_chunks_is_redacted(proxies, upstream, chunked, where):
    event = _key_event()
    start = event.index(KEY)
    upstream.state.responder = sse_responder(
        [gemini_event(9150)] + _split(event, start + where) + [gemini_event(9160)],
        chunked=chunked, delay=0.05,
    )
    proxy = _proxy(proxies, upstream)
    status, headers, body = send(proxy.port, headers=AUTH)
    assert status == 200
    _clean(headers, body)
    assert b"9160" in body


@pytest.mark.parametrize("chunked", [False, True], ids=["close-delimited", "http-chunked"])
def test_key_split_byte_by_byte_is_redacted(proxies, upstream, chunked):
    event = _key_event()
    start = event.index(KEY)
    pieces = [event[:start]] + [bytes([b]) for b in KEY] + [event[start + len(KEY):]]
    upstream.state.responder = sse_responder(pieces, chunked=chunked)
    proxy = _proxy(proxies, upstream)
    status, headers, body = send(proxy.port, headers=AUTH)
    assert status == 200
    _clean(headers, body)


@pytest.mark.parametrize("brk", [b"\n", b"\r\n"], ids=["lf", "crlf"])
def test_key_split_by_a_bare_line_break_is_redacted(proxies, upstream, brk):
    half = len(FAKE_GEMINI_KEY) // 2
    event = b"data: {\"a\":\"" + KEY[:half] + brk + KEY[half:] + b"\"}\n\n"
    upstream.state.responder = sse_responder([event[:20], event[20:]])
    proxy = _proxy(proxies, upstream)
    status, headers, body = send(proxy.port, headers=AUTH)
    assert status == 200
    _clean(headers, body)
    assert KEY[:half] + brk + KEY[half:] not in body
