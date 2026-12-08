"""P4a pins 2 and 4: what reaches upstream, and what never does (SPEC.md sections 2 and 4)."""

from __future__ import annotations

import pytest

from .conftest import (
    API_KEY_HEADER,
    FAKE_ANTHROPIC_KEY,
    FAKE_GEMINI_KEY,
    GEMINI_MODEL_PATH,
    GEMINI_PATH,
    SLOT,
    anthropic_route,
    gemini_route,
    make_proxy,
    raw_exchange,
    send,
    status_of,
)

AUTHS = {
    "api-key-header": [(API_KEY_HEADER, SLOT)],
    "x-slot-token": [("X-Slot-Token", SLOT)],
    "bearer": [("Authorization", f"Bearer {SLOT}")],
}


def _proxy(proxies, routes, **kw):
    proxy = make_proxy(routes, **kw)
    proxies.append(proxy)
    return proxy


def _no_slot_token_anywhere(seen) -> None:
    for name, value in seen.headers:
        assert SLOT not in name and SLOT not in value, f"slot token forwarded in {name}"
    assert SLOT not in seen.path


def test_agy_request_reaches_upstream_with_the_real_key_only(proxies, upstream):
    proxy = _proxy(proxies, [gemini_route(upstream)])
    status, _, _ = send(proxy.port, headers=[
        (API_KEY_HEADER, SLOT),
        ("user-agent", "google-genai-sdk/1.80.0 gl-go/1.24"),
        ("x-goog-api-client", "google-genai-sdk/1.80.0"),
    ])
    assert status == 200
    (seen,) = upstream.state.seen
    assert seen.method == "POST"
    assert seen.path == GEMINI_PATH
    lower = seen.lower()
    assert lower[API_KEY_HEADER] == [FAKE_GEMINI_KEY]
    assert "x-slot-token" not in lower and "authorization" not in lower and "x-api-key" not in lower
    _no_slot_token_anywhere(seen)


@pytest.mark.parametrize("auth", list(AUTHS))
def test_client_api_key_headers_are_always_stripped(proxies, upstream, auth):
    """The route injects Authorization, not x-goog-api-key: a client x-goog-api-key or
    x-api-key must still never be forwarded, whatever authenticated the request."""
    route = gemini_route(upstream, inject={"Authorization": "Bearer " + FAKE_GEMINI_KEY})
    proxy = _proxy(proxies, [route])
    headers = list(AUTHS[auth])
    if auth != "api-key-header":
        headers.append((API_KEY_HEADER, "client-supplied-goog-0000"))
    headers.append(("x-api-key", "client-supplied-api-0000"))
    status, _, _ = send(proxy.port, headers=headers)
    assert status == 200
    (seen,) = upstream.state.seen
    lower = seen.lower()
    assert API_KEY_HEADER not in lower
    assert "x-api-key" not in lower
    assert lower["authorization"] == ["Bearer " + FAKE_GEMINI_KEY]
    _no_slot_token_anywhere(seen)


def test_client_api_key_headers_are_stripped_when_the_option_is_off(proxies, upstream):
    proxy = _proxy(proxies, [anthropic_route(upstream)], api_key_header=None)
    status, _, _ = send(proxy.port, path="/v1/messages", headers=[
        ("X-Slot-Token", SLOT),
        (API_KEY_HEADER, "client-supplied-goog-0000"),
        ("x-api-key", "client-supplied-api-0000"),
    ])
    assert status == 200
    (seen,) = upstream.state.seen
    lower = seen.lower()
    assert API_KEY_HEADER not in lower
    assert lower["x-api-key"] == [FAKE_ANTHROPIC_KEY]


def test_injected_key_replaces_the_client_value_exactly_once(proxies, upstream):
    proxy = _proxy(proxies, [gemini_route(upstream)])
    status, _, _ = send(proxy.port, headers=[(API_KEY_HEADER, SLOT)])
    assert status == 200
    raw = [v for n, v in upstream.state.seen[0].headers if n.lower() == API_KEY_HEADER]
    assert raw == [FAKE_GEMINI_KEY]


@pytest.mark.parametrize("path", [
    pytest.param(GEMINI_MODEL_PATH + "?alt=sse&key=anything-0000", id="key-with-alt"),
    pytest.param(GEMINI_MODEL_PATH + "?key=anything-0000", id="key-alone"),
    pytest.param(GEMINI_MODEL_PATH + f"?alt=sse&key={SLOT}", id="key-is-slot-token"),
    pytest.param(GEMINI_MODEL_PATH + "?alt=sse&KEY=anything-0000", id="key-upper"),
    pytest.param(GEMINI_MODEL_PATH + "?alt=sse&foo=1", id="extra-query-key"),
    pytest.param(GEMINI_MODEL_PATH + "?alt=sse&alt=json&upload_protocol=raw", id="extra-after-repeat"),
    pytest.param(GEMINI_MODEL_PATH + "?alt=sse&$fields=x", id="system-parameter"),
    pytest.param("/v1beta/models/gemini-3.6-flash:generateContent?alt=sse", id="other-method"),
    pytest.param("/v1beta/models?alt=sse", id="model-list"),
    pytest.param("/v1beta/cachedContents?alt=sse", id="other-resource"),
])
@pytest.mark.parametrize("auth", ["api-key-header", "x-slot-token"])
def test_off_allowlist_query_or_path_is_403(proxies, upstream, path, auth):
    proxy = _proxy(proxies, [gemini_route(upstream)])
    # Control: the allowed request with the same credential goes through.
    assert send(proxy.port, headers=AUTHS[auth])[0] == 200
    before = len(upstream.state.seen)
    status, _, body = send(proxy.port, path=path, headers=AUTHS[auth])
    assert status == 403
    assert len(upstream.state.seen) == before
    assert FAKE_GEMINI_KEY.encode() not in body


@pytest.mark.parametrize("auth", ["api-key-header", "x-slot-token"])
@pytest.mark.parametrize("target", [
    "generativelanguage.googleapis.com:443",
    "play.googleapis.com:443",
    "127.0.0.1:1",
])
def test_connect_is_403(proxies, upstream, auth, target):
    proxy = _proxy(proxies, [gemini_route(upstream)])
    assert send(proxy.port, headers=AUTHS[auth])[0] == 200
    before = len(upstream.state.seen)
    name, value = AUTHS[auth][0]
    raw = raw_exchange(
        proxy.port,
        f"CONNECT {target} HTTP/1.1\r\nHost: {target}\r\n{name}: {value}\r\n\r\n".encode(),
    )
    assert status_of(raw) == 403
    assert len(upstream.state.seen) == before
    assert FAKE_GEMINI_KEY.encode() not in raw
