"""P4a scope addition from L-DSH0: the option also takes "x-api-key" for the deepseek route
(dsh speaks the Anthropic Messages protocol, `POST <base>/v1/messages`, SSE, key in `x-api-key`,
no Bearer). SPEC.md section 9."""

from __future__ import annotations

import json

import pytest

from .conftest import (
    API_KEY_HEADER,
    FAKE_ANTHROPIC_KEY,
    GEMINI_PATH,
    SLOT,
    TOKEN,
    WRONG_SLOT,
    anthropic_route,
    gemini_route,
    make_proxy,
    new_slot,
    send,
    sse_responder,
    wait_tokens,
)
from .test_metering import ANTHROPIC_SSE

OPTIONS = ["x-goog-api-key", "x-api-key"]
DSH_BODY = json.dumps({"model": "deepseek-official", "max_tokens": 500, "stream": True,
                       "messages": [{"role": "user", "content": "hi"}]}).encode()


def _proxy(proxies, routes, **kw):
    proxy = make_proxy(routes, **kw)
    proxies.append(proxy)
    return proxy


def _routes(upstream, option):
    """The route that goes with each option: gemini for x-goog-api-key, the Anthropic-shaped
    deepseek route for x-api-key. Both inject the real key under the option's header name."""
    if option == "x-api-key":
        return [anthropic_route(upstream, name="deepseek")], "/v1/messages", DSH_BODY
    return [gemini_route(upstream)], GEMINI_PATH, None


def _send(proxy, path, body, headers):
    if body is None:
        return send(proxy.port, path=path, headers=headers)
    return send(proxy.port, path=path, headers=headers, body=body)


def test_x_api_key_is_an_accepted_value(upstream):
    proxy = make_proxy([anthropic_route(upstream)], api_key_header="x-api-key", start=False)
    assert proxy.api_key_header == "x-api-key"


@pytest.mark.parametrize("bad", ["x-goog-api-key-2", "api-key", "x-api-keys", "proxy-authorization"])
def test_other_values_are_refused(upstream, bad):
    with pytest.raises(ValueError):
        make_proxy([anthropic_route(upstream)], api_key_header=bad, start=False)


@pytest.mark.parametrize("option", OPTIONS)
@pytest.mark.parametrize("presented", OPTIONS)
def test_token_is_accepted_only_in_the_configured_header(proxies, upstream, option, presented):
    routes, path, body = _routes(upstream, option)
    proxy = _proxy(proxies, routes, api_key_header=option)
    status, _, _ = _send(proxy, path, body, [(presented, SLOT)])
    if presented == option:
        assert status == 200
        assert len(upstream.state.seen) == 1
    else:
        assert status == 403
        assert upstream.state.seen == []


@pytest.mark.parametrize("option", OPTIONS)
def test_token_in_either_header_is_403_when_the_option_is_off(proxies, upstream, option):
    routes, path, body = _routes(upstream, option)
    proxy = _proxy(proxies, routes, api_key_header=None)
    assert _send(proxy, path, body, [(option, SLOT)])[0] == 403
    assert upstream.state.seen == []


@pytest.mark.parametrize("headers", [
    pytest.param([], id="absent"),
    pytest.param([("x-api-key", "")], id="empty"),
    pytest.param([("x-api-key", WRONG_SLOT)], id="wrong"),
    pytest.param([("x-api-key", SLOT), ("x-api-key", SLOT)], id="duplicated"),
    pytest.param([("X-Slot-Token", WRONG_SLOT), ("x-api-key", SLOT)], id="wrong-x-slot-token-first"),
    pytest.param([("Authorization", f"Bearer {WRONG_SLOT}"), ("x-api-key", SLOT)], id="wrong-bearer-first"),
])
def test_x_api_key_refusals(proxies, upstream, headers):
    proxy = _proxy(proxies, [anthropic_route(upstream, name="deepseek")], api_key_header="x-api-key")
    assert send(proxy.port, path="/v1/messages", headers=headers, body=DSH_BODY)[0] == 403
    assert upstream.state.seen == []


def test_x_api_key_client_copy_is_stripped_and_the_real_key_injected(proxies, upstream):
    proxy = _proxy(proxies, [anthropic_route(upstream, name="deepseek")], api_key_header="x-api-key")
    status, _, body = send(proxy.port, path="/v1/messages", headers=[
        ("x-api-key", SLOT), (API_KEY_HEADER, "client-supplied-goog-0000"),
        ("anthropic-version", "2023-06-01"),
    ], body=DSH_BODY)
    assert status == 200
    (seen,) = upstream.state.seen
    assert seen.path == "/v1/messages"
    raw = [v for n, v in seen.headers if n.lower() == "x-api-key"]
    assert raw == [FAKE_ANTHROPIC_KEY]
    lower = seen.lower()
    assert API_KEY_HEADER not in lower
    assert "authorization" not in lower and "x-slot-token" not in lower
    assert lower["anthropic-version"] == ["2023-06-01"]
    for name, value in seen.headers:
        assert SLOT not in value, f"slot token forwarded in {name}"
    assert FAKE_ANTHROPIC_KEY.encode() not in body


def test_x_api_key_stripped_even_when_the_route_injects_another_header(proxies, upstream):
    route = anthropic_route(upstream, name="deepseek")
    route = type(route)(name=route.name, upstream_base=route.upstream_base, allow=route.allow,
                        inject_headers={"Authorization": "Bearer " + FAKE_ANTHROPIC_KEY},
                        local=True, default_max_tokens=1)
    proxy = _proxy(proxies, [route], api_key_header="x-api-key")
    assert send(proxy.port, path="/v1/messages", headers=[("x-api-key", SLOT)], body=DSH_BODY)[0] == 200
    lower = upstream.state.seen[0].lower()
    assert "x-api-key" not in lower
    assert lower["authorization"] == ["Bearer " + FAKE_ANTHROPIC_KEY]


def test_x_api_key_route_keeps_anthropic_sse_summing(proxies, upstream):
    upstream.state.responder = sse_responder(ANTHROPIC_SSE)
    proxy = _proxy(proxies, [anthropic_route(upstream, name="deepseek")], api_key_header="x-api-key")
    status, _, body = send(proxy.port, path="/v1/messages", headers=[("x-api-key", SLOT)], body=DSH_BODY)
    assert status == 200
    assert b"message_delta" in body
    assert wait_tokens(proxy, 56) == 56  # 30 + 1 + 25


def test_x_api_key_redacts_the_real_key_in_sse(proxies, upstream):
    key = FAKE_ANTHROPIC_KEY.encode()
    event = b'data: {"type":"content_block_delta","delta":{"text":"' + key + b'"}}\n\n'
    cut = event.index(key) + 7
    upstream.state.responder = sse_responder([event[:cut], event[cut:]], chunked=True, delay=0.05)
    proxy = _proxy(proxies, [anthropic_route(upstream, name="deepseek")], api_key_header="x-api-key")
    status, headers, body = send(proxy.port, path="/v1/messages", headers=[("x-api-key", SLOT)],
                                 body=DSH_BODY)
    assert status == 200
    assert key not in body and SLOT.encode() not in body


def test_backend_passes_x_api_key_through(backend, worktree, upstream):
    vm = new_slot(backend, worktree)
    caps = {"max_request_bytes": 1 << 20, "max_response_bytes": 1 << 20, "max_requests": 20,
            "max_tokens": 1_000_000}
    proxy = backend.bridge_proxy(vm, [anthropic_route(upstream, name="deepseek")],
                                 api_key_header="x-api-key", **caps)
    assert proxy.api_key_header == "x-api-key"
    assert proxy.bearer_auth is True
    proxy.bind_host, proxy.bind_port = "127.0.0.1", 0  # test-only: the gateway is not a real interface
    proxy.allowed_sources.append("127.0.0.1/32")
    proxy.start()
    try:
        status, _, _ = send(proxy.port, path="/v1/messages", headers=[("x-api-key", TOKEN)], body=DSH_BODY)
        assert status == 200
        raw = [v for n, v in upstream.state.seen[0].headers if n.lower() == "x-api-key"]
        assert raw == [FAKE_ANTHROPIC_KEY]
    finally:
        proxy.stop()
