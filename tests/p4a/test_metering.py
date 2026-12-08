"""P4a pins 5 and 6: Gemini cumulative metering, Anthropic summing unchanged, the default cap
(SPEC.md sections 5 and 6)."""

from __future__ import annotations

import json

import pytest

from .conftest import (
    API_KEY_HEADER,
    GEMINI_BODY,
    GEMINI_BODY_NO_CAP,
    SLOT,
    anthropic_route,
    gemini_event,
    gemini_route,
    make_proxy,
    send,
    sse_responder,
    wait_tokens,
)

AUTHS = {
    "api-key-header": [(API_KEY_HEADER, SLOT)],
    "x-slot-token": [("X-Slot-Token", SLOT)],
}
RESERVED = 2048  # generationConfig.maxOutputTokens in GEMINI_BODY


def _proxy(proxies, routes, **kw):
    proxy = make_proxy(routes, **kw)
    proxies.append(proxy)
    return proxy


@pytest.mark.parametrize("auth", list(AUTHS))
@pytest.mark.parametrize("chunked", [False, True], ids=["close-delimited", "http-chunked"])
def test_gemini_tokens_are_the_last_cumulative_total_not_the_sum(proxies, upstream, auth, chunked):
    totals = [9142, 9150, 9163]
    upstream.state.responder = sse_responder([gemini_event(t) for t in totals], chunked=chunked)
    proxy = _proxy(proxies, [gemini_route(upstream)])
    status, _, body = send(proxy.port, headers=AUTHS[auth], body=GEMINI_BODY)
    assert status == 200
    assert body.count(b"usageMetadata") == 3
    assert wait_tokens(proxy, 9163) == 9163
    assert proxy.stats()["tokens_used"] != sum(totals)


def test_gemini_last_total_wins_when_later_chunks_carry_no_usage(proxies, upstream):
    tail = b'data: {"candidates":[{"content":{"parts":[{"text":"."}]},"finishReason":"STOP"}]}\r\n\r\n'
    upstream.state.responder = sse_responder([gemini_event(9142), gemini_event(9155), tail])
    proxy = _proxy(proxies, [gemini_route(upstream)])
    assert send(proxy.port, headers=AUTHS["api-key-header"])[0] == 200
    assert wait_tokens(proxy, 9155) == 9155


def test_gemini_single_chunk_counts_its_total(proxies, upstream):
    upstream.state.responder = sse_responder([gemini_event(9142)])
    proxy = _proxy(proxies, [gemini_route(upstream)])
    assert send(proxy.port, headers=AUTHS["api-key-header"])[0] == 200
    assert wait_tokens(proxy, 9142) == 9142


def test_gemini_requests_add_up_per_request_last_totals(proxies, upstream):
    proxy = _proxy(proxies, [gemini_route(upstream)])
    upstream.state.responder = sse_responder([gemini_event(100, prompt=90), gemini_event(120, prompt=90)])
    assert send(proxy.port, headers=AUTHS["api-key-header"])[0] == 200
    assert wait_tokens(proxy, 120) == 120
    upstream.state.responder = sse_responder([gemini_event(200, prompt=150), gemini_event(260, prompt=150)])
    assert send(proxy.port, headers=AUTHS["api-key-header"])[0] == 200
    assert wait_tokens(proxy, 380) == 380


@pytest.mark.parametrize("bad", ["9163", True, -5, 10**12, None, 9163.5])
def test_gemini_invalid_total_leaves_the_reservation_standing(proxies, upstream, bad):
    upstream.state.responder = sse_responder([gemini_event(bad)])
    proxy = _proxy(proxies, [gemini_route(upstream)])
    assert send(proxy.port, headers=AUTHS["api-key-header"])[0] == 200
    assert wait_tokens(proxy, RESERVED) == RESERVED


def test_gemini_cumulative_total_respects_the_token_cap_on_the_next_request(proxies, upstream):
    """After a stream whose last total is 9163, only max_tokens - 9163 remains; the sum
    (27455) would wrongly exhaust a 20000 budget and refuse the next call."""
    totals = [9142, 9150, 9163]
    upstream.state.responder = sse_responder([gemini_event(t) for t in totals])
    proxy = _proxy(proxies, [gemini_route(upstream)], max_tokens=20_000)
    assert send(proxy.port, headers=AUTHS["api-key-header"])[0] == 200
    assert wait_tokens(proxy, 9163) == 9163
    upstream.state.responder = sse_responder([gemini_event(100, prompt=90)])
    assert send(proxy.port, headers=AUTHS["api-key-header"])[0] == 200


ANTHROPIC_SSE = [
    b"event: message_start\n",
    b'data: {"type":"message_start","message":{"usage":{"input_tokens":30,"output_tokens":1}}}\n\n',
    b"event: content_block_delta\n",
    b'data: {"type":"content_block_delta","delta":{"type":"text_delta","text":"hi"}}\n\n',
    b"event: message_delta\n",
    b'data: {"type":"message_delta","usage":{"output_tokens":25}}\n\n',
    b"event: message_stop\n",
    b'data: {"type":"message_stop"}\n\n',
]


@pytest.mark.parametrize("api_key_header", [None, "x-goog-api-key"], ids=["option-off", "option-on"])
def test_anthropic_sse_usage_still_sums(proxies, upstream, api_key_header):
    upstream.state.responder = sse_responder(ANTHROPIC_SSE)
    proxy = _proxy(proxies, [anthropic_route(upstream)], api_key_header=api_key_header)
    body = json.dumps({"model": "m", "max_tokens": 500, "messages": []}).encode()
    status, _, _ = send(proxy.port, path="/v1/messages",
                        headers=[("Authorization", f"Bearer {SLOT}")], body=body)
    assert status == 200
    assert wait_tokens(proxy, 56) == 56  # 30 + 1 + 25, as P1b r2 pinned


@pytest.mark.parametrize("auth", list(AUTHS))
def test_body_without_a_cap_gets_default_max_tokens_and_is_not_400(proxies, upstream, auth):
    proxy = _proxy(proxies, [gemini_route(upstream, default_max_tokens=4096)])
    status, _, _ = send(proxy.port, headers=AUTHS[auth], body=GEMINI_BODY_NO_CAP)
    assert status == 200
    assert len(upstream.state.seen) == 1
    # Upstream reported no usage: the default reservation stands.
    assert wait_tokens(proxy, 4096) == 4096


@pytest.mark.parametrize("auth", list(AUTHS))
def test_default_max_tokens_is_what_the_cap_check_reserves(proxies, upstream, auth):
    proxy = _proxy(proxies, [gemini_route(upstream, default_max_tokens=4096)], max_tokens=4095)
    status, _, _ = send(proxy.port, headers=AUTHS[auth], body=GEMINI_BODY_NO_CAP)
    assert status == 429
    assert upstream.state.seen == []
    roomy = _proxy(proxies, [gemini_route(upstream, default_max_tokens=4096)], max_tokens=4096)
    assert send(roomy.port, headers=AUTHS[auth], body=GEMINI_BODY_NO_CAP)[0] == 200


def test_default_max_tokens_metered_body_then_gemini_usage_settles(proxies, upstream):
    upstream.state.responder = sse_responder([gemini_event(9142), gemini_event(9170)])
    proxy = _proxy(proxies, [gemini_route(upstream, default_max_tokens=4096)])
    assert send(proxy.port, headers=AUTHS["api-key-header"], body=GEMINI_BODY_NO_CAP)[0] == 200
    assert wait_tokens(proxy, 9170) == 9170
