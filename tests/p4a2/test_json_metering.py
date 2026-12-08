"""P4a2 pin 1: non-SSE (JSON) responses meter Gemini usageMetadata.totalTokenCount
(SPEC.md section 1)."""

from __future__ import annotations

import json
from typing import Any

import pytest

from .conftest import (
    ANTHROPIC_BODY,
    API_KEY_HEADER,
    GEMINI_MODEL_PATH,
    SLOT,
    anthropic_route,
    gemini_route,
    json_responder,
    make_proxy,
    send,
    wait_tokens,
)

AUTH = [(API_KEY_HEADER, SLOT)]
RESERVED = 2048  # generationConfig.maxOutputTokens of the default body
# The non-SSE Gemini paths the route allowlist lets through (query keys within {alt}).
JSON_PATHS = {
    "alt-json": GEMINI_MODEL_PATH + "?alt=json",
    "no-alt": GEMINI_MODEL_PATH,
}


def _body(max_output: int = RESERVED) -> bytes:
    return json.dumps({
        "contents": [{"role": "user", "parts": [{"text": "say ok"}]}],
        "generationConfig": {"maxOutputTokens": max_output},
    }).encode()


def _chunk(total: Any = None, *, with_usage: bool = True, text: str = "ok") -> dict[str, Any]:
    out: dict[str, Any] = {
        "candidates": [{"content": {"role": "model", "parts": [{"text": text}]}}],
        "modelVersion": "gemini-3.6-flash",
    }
    if with_usage:
        out["usageMetadata"] = {"totalTokenCount": total}
    return out


def _dumps(obj: Any) -> bytes:
    return json.dumps(obj, separators=(",", ":")).encode()


def _proxy(proxies, routes, **kw):
    proxy = make_proxy(routes, **kw)
    proxies.append(proxy)
    return proxy


# ---- object body


@pytest.mark.parametrize("path", list(JSON_PATHS))
def test_json_object_meters_total_token_count(proxies, upstream, path):
    payload = _dumps({
        **_chunk(),
        "usageMetadata": {"promptTokenCount": 9141, "candidatesTokenCount": 22,
                          "totalTokenCount": 9163},
    })
    upstream.state.responder = json_responder(payload)
    proxy = _proxy(proxies, [gemini_route(upstream)])
    status, _, body = send(proxy.port, path=JSON_PATHS[path], headers=AUTH, body=_body())
    assert status == 200
    assert json.loads(body) == json.loads(payload)
    assert len(upstream.state.seen) == 1
    assert wait_tokens(proxy, 9163) == 9163


@pytest.mark.parametrize("path", list(JSON_PATHS))
def test_small_reservation_does_not_hide_large_json_usage(proxies, upstream, path):
    """The evasion the reviews found: declare 1 output token, get a large bill back."""
    upstream.state.responder = json_responder(_dumps(_chunk(50_000)))
    proxy = _proxy(proxies, [gemini_route(upstream)], max_tokens=60_000)
    assert send(proxy.port, path=JSON_PATHS[path], headers=AUTH, body=_body(1))[0] == 200
    assert wait_tokens(proxy, 50_000) == 50_000
    # 50000 used + 20000 declared > 60000: refused, nothing reaches upstream.
    status, _, _ = send(proxy.port, path=JSON_PATHS[path], headers=AUTH, body=_body(20_000))
    assert status == 429
    assert len(upstream.state.seen) == 1
    assert proxy.stats()["tokens_used"] == 50_000


def test_json_requests_add_their_own_totals(proxies, upstream):
    proxy = _proxy(proxies, [gemini_route(upstream)])
    for total in (120, 260):
        upstream.state.responder = json_responder(_dumps(_chunk(total)))
        assert send(proxy.port, path=JSON_PATHS["alt-json"], headers=AUTH, body=_body())[0] == 200
    assert wait_tokens(proxy, 380) == 380


@pytest.mark.parametrize("total", [0, 10**9], ids=["zero", "upper-bound"])
def test_json_total_bounds_are_inclusive(proxies, upstream, total):
    upstream.state.responder = json_responder(_dumps(_chunk(total)))
    proxy = _proxy(proxies, [gemini_route(upstream)])
    assert send(proxy.port, path=JSON_PATHS["alt-json"], headers=AUTH, body=_body())[0] == 200
    assert wait_tokens(proxy, total) == total


INVALID_TOTALS = [
    pytest.param("9163", id="string"),
    pytest.param(True, id="bool-true"),
    pytest.param(False, id="bool-false"),
    pytest.param(-1, id="negative"),
    pytest.param(10**9 + 1, id="over-bound"),
    pytest.param(10**12, id="huge"),
    pytest.param(None, id="null"),
    pytest.param(9163.0, id="float"),
    pytest.param([9163], id="list"),
]


@pytest.mark.parametrize("total", INVALID_TOTALS)
def test_invalid_json_total_is_ignored_and_the_reservation_stands(proxies, upstream, total):
    upstream.state.responder = json_responder(_dumps(_chunk(total)))
    proxy = _proxy(proxies, [gemini_route(upstream)])
    assert send(proxy.port, path=JSON_PATHS["alt-json"], headers=AUTH, body=_body())[0] == 200
    assert wait_tokens(proxy, RESERVED) == RESERVED


@pytest.mark.parametrize("meta", [[{"totalTokenCount": 9163}], "9163", 9163, None],
                         ids=["list", "string", "int", "null"])
def test_usage_metadata_that_is_not_an_object_is_ignored(proxies, upstream, meta):
    upstream.state.responder = json_responder(_dumps({**_chunk(with_usage=False),
                                                      "usageMetadata": meta}))
    proxy = _proxy(proxies, [gemini_route(upstream)])
    assert send(proxy.port, path=JSON_PATHS["alt-json"], headers=AUTH, body=_body())[0] == 200
    assert wait_tokens(proxy, RESERVED) == RESERVED


# ---- array body (streamGenerateContent without alt=sse answers a JSON array of chunks)


@pytest.mark.parametrize("path", list(JSON_PATHS))
def test_json_array_meters_the_last_cumulative_total_not_the_sum(proxies, upstream, path):
    totals = [9142, 9150, 9163]
    upstream.state.responder = json_responder(_dumps([_chunk(t) for t in totals]))
    proxy = _proxy(proxies, [gemini_route(upstream)])
    assert send(proxy.port, path=JSON_PATHS[path], headers=AUTH, body=_body())[0] == 200
    assert wait_tokens(proxy, 9163) == 9163
    assert proxy.stats()["tokens_used"] != sum(totals)


def test_json_array_later_chunks_without_usage_do_not_change_it(proxies, upstream):
    chunks = [_chunk(9142), _chunk(9155), _chunk(with_usage=False, text=".")]
    upstream.state.responder = json_responder(_dumps(chunks))
    proxy = _proxy(proxies, [gemini_route(upstream)])
    assert send(proxy.port, path=JSON_PATHS["alt-json"], headers=AUTH, body=_body())[0] == 200
    assert wait_tokens(proxy, 9155) == 9155


def test_json_array_invalid_trailing_total_does_not_replace_a_valid_one(proxies, upstream):
    chunks = [_chunk(9142), _chunk("bad"), _chunk(-5)]
    upstream.state.responder = json_responder(_dumps(chunks))
    proxy = _proxy(proxies, [gemini_route(upstream)])
    assert send(proxy.port, path=JSON_PATHS["alt-json"], headers=AUTH, body=_body())[0] == 200
    assert wait_tokens(proxy, 9142) == 9142


def test_json_array_large_usage_trips_the_cap(proxies, upstream):
    upstream.state.responder = json_responder(_dumps([_chunk(30_000), _chunk(50_000)]))
    proxy = _proxy(proxies, [gemini_route(upstream)], max_tokens=60_000)
    assert send(proxy.port, path=JSON_PATHS["no-alt"], headers=AUTH, body=_body(1))[0] == 200
    assert wait_tokens(proxy, 50_000) == 50_000
    assert send(proxy.port, path=JSON_PATHS["no-alt"], headers=AUTH, body=_body(20_000))[0] == 429
    assert len(upstream.state.seen) == 1


@pytest.mark.parametrize("payload", [
    pytest.param([], id="empty"),
    pytest.param([_chunk(with_usage=False)], id="no-usage"),
    pytest.param([_chunk("x"), _chunk(None)], id="all-invalid"),
    pytest.param([9163, "9163", None], id="non-objects"),
])
def test_json_array_without_a_valid_total_keeps_the_reservation(proxies, upstream, payload):
    upstream.state.responder = json_responder(_dumps(payload))
    proxy = _proxy(proxies, [gemini_route(upstream)])
    assert send(proxy.port, path=JSON_PATHS["alt-json"], headers=AUTH, body=_body())[0] == 200
    assert wait_tokens(proxy, RESERVED) == RESERVED


# ---- Anthropic JSON usage unchanged, and both shapes in one object


@pytest.mark.parametrize("option", [None, "x-api-key"], ids=["option-off", "x-api-key"])
def test_anthropic_json_usage_is_unchanged(proxies, upstream, option):
    payload = _dumps({"id": "msg_1", "type": "message",
                      "usage": {"input_tokens": 30, "output_tokens": 25}})
    upstream.state.responder = json_responder(payload)
    proxy = _proxy(proxies, [anthropic_route(upstream)], api_key_header=option)
    status, _, _ = send(proxy.port, path="/v1/messages",
                        headers=[("Authorization", f"Bearer {SLOT}")], body=ANTHROPIC_BODY)
    assert status == 200
    assert wait_tokens(proxy, 55) == 55


def test_anthropic_json_usage_on_the_gemini_route_still_counts(proxies, upstream):
    upstream.state.responder = json_responder(
        _dumps({"usage": {"input_tokens": 30, "output_tokens": 25}}))
    proxy = _proxy(proxies, [gemini_route(upstream)])
    assert send(proxy.port, path=JSON_PATHS["alt-json"], headers=AUTH, body=_body())[0] == 200
    assert wait_tokens(proxy, 55) == 55


@pytest.mark.parametrize(("usage", "total", "expected"), [
    pytest.param({"input_tokens": 30, "output_tokens": 25}, 9163, 55 + 9163, id="both-valid-sum"),
    pytest.param({"input_tokens": 30, "output_tokens": 25}, "bad", 55, id="gemini-invalid"),
    pytest.param({"input_tokens": -30, "output_tokens": 25}, 9163, 9163, id="anthropic-invalid"),
    pytest.param({"input_tokens": "x"}, None, RESERVED, id="both-invalid"),
])
def test_both_usage_shapes_in_one_object_add(proxies, upstream, usage, total, expected):
    upstream.state.responder = json_responder(_dumps({**_chunk(total), "usage": usage}))
    proxy = _proxy(proxies, [gemini_route(upstream)])
    assert send(proxy.port, path=JSON_PATHS["alt-json"], headers=AUTH, body=_body())[0] == 200
    assert wait_tokens(proxy, expected) == expected
