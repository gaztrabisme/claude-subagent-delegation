"""The dsh route: one Anthropic Messages path on DeepSeek's Anthropic endpoint, the real key
injected host-side as x-api-key, checked against the real BridgeProxy on loopback
(SPEC section 3)."""

from __future__ import annotations

import dataclasses
import json
import re
import time

import pytest

from subagent.bridge_proxy import Route
from tests.conftest import make_settings

from .conftest import (
    API_KEY_HEADER,
    DEEPSEEK_BASE,
    DSH_MODEL,
    FAKE_KEY,
    KEY_ENV,
    MESSAGES_PATH,
    SLOT,
    dsh_table,
    make_proxy,
    send,
    sse_responder,
)

NAME = "ds"

# The request shape the probe recorded (L-DSH0 section 3), shortened.
DSH_BODY = json.dumps({
    "model": DSH_MODEL,
    "stream": True,
    "max_tokens": 256000,
    "thinking": {"type": "enabled"},
    "output_config": {"effort": "high"},
    "system": "You are dsh.",
    "messages": [{"role": "user", "content": [{"type": "text", "text": "say ok"}]}],
    "tools": [{"name": "bash", "description": "run", "input_schema": {"type": "object"}}],
    "dsh_session_log": {"events": [{"type": "session", "cwd": "/workspace"}]},
    "dsh_plugin_packages": [{"name": "@deepseek-ai/dsh-base"}],
}).encode()
DSH_HEADERS = [
    ("x-api-key", SLOT),
    ("anthropic-version", "2023-06-01"),
    ("accept", "text/event-stream"),
    ("user-agent", "deepseek-harness/0.2.2-rc.5 dsh-profile/headless"),
]
SSE = [
    b'event: message_start\ndata: {"type":"message_start","message":{"id":"m1","usage":'
    b'{"input_tokens":120,"output_tokens":1}}}\n\n',
    b'event: content_block_delta\ndata: {"type":"content_block_delta","index":0,"delta":'
    b'{"type":"text_delta","text":"ok"}}\n\n',
    b'event: message_delta\ndata: {"type":"message_delta","usage":{"output_tokens":5}}\n\n',
    b'event: message_stop\ndata: {"type":"message_stop"}\n\n',
]


def _cfg(tmp_path, **over):
    settings = make_settings(tmp_path, providers={NAME: dsh_table(**over)})
    return settings.provider(NAME)


def _route(cfg) -> Route:
    from subagent import container_driver as cd

    return cd.harness_for(cfg).route(cfg)


def _allowed(route: Route, method: str, path: str, query: set[str]) -> bool:
    """The BridgeProxy matcher (P4a-locked semantics): method, fullmatch, query subset."""
    for m, regex, keys in route.allow:
        if m.upper() == method.upper() and re.fullmatch(regex, path) and query <= set(keys):
            return True
    return False


@pytest.fixture
def keyed(monkeypatch):
    monkeypatch.setenv(KEY_ENV, FAKE_KEY)


def test_the_route_is_one_deepseek_route_with_the_key_in_x_api_key(tmp_path, keyed):
    route = _route(_cfg(tmp_path))
    assert isinstance(route, Route)
    assert route.name == "deepseek"
    assert route.upstream_base == DEEPSEEK_BASE
    assert route.inject_headers == {API_KEY_HEADER: FAKE_KEY}
    assert route.local is False


def test_the_upstream_follows_the_lane_base_url(tmp_path, keyed):
    cfg = _cfg(tmp_path, base_url="https://deepseek.example.test/anthropic")
    assert _route(cfg).upstream_base == cfg.base_url


def test_the_allowlist_is_exactly_post_v1_messages_with_no_query(tmp_path, keyed):
    route = _route(_cfg(tmp_path))
    assert len(route.allow) == 1
    method, _, keys = route.allow[0]
    assert method.upper() == "POST"
    assert set(keys) == set()
    assert _allowed(route, "POST", MESSAGES_PATH, set())


@pytest.mark.parametrize("method, path, query", [
    ("GET", "/v1/messages", set()),
    ("POST", "/v1/messages", {"beta"}),
    ("POST", "/v1/messages", {"key"}),
    ("POST", "/v1/messages/count_tokens", set()),
    ("POST", "/v1/messages/batches", set()),
    ("POST", "/v1/messages/", set()),
    ("POST", "/v1/messagesX", set()),
    ("POST", "/v1/complete", set()),
    ("GET", "/v1/models", set()),
    ("GET", "/models", set()),
    ("POST", "/v1/files", set()),
    ("POST", "/anthropic/v1/messages", set()),
    ("POST", "/v1/chat/completions", set()),
    ("POST", "/chat/completions", set()),
    ("POST", "/", set()),
    ("POST", "/v1/messages\n", set()),
])
def test_every_other_request_is_denied(tmp_path, keyed, method, path, query):
    route = _route(_cfg(tmp_path))
    assert not _allowed(route, method, path, query)


def test_the_route_injects_nothing_but_the_key(tmp_path, keyed):
    route = _route(_cfg(tmp_path))
    lowered = {k.lower() for k in route.inject_headers}
    assert lowered == {API_KEY_HEADER}
    assert "authorization" not in lowered and "x-slot-token" not in lowered


def test_without_the_key_the_route_is_refused(tmp_path, monkeypatch):
    monkeypatch.delenv(KEY_ENV, raising=False)
    cfg = _cfg(tmp_path)
    with pytest.raises(ValueError):
        _route(cfg)


def test_without_a_base_url_the_route_is_refused(tmp_path, keyed):
    cfg = dataclasses.replace(_cfg(tmp_path), base_url="")
    with pytest.raises(ValueError):
        _route(cfg)


# --- through the real BridgeProxy on loopback ------------------------------------------


def _loopback_proxy(tmp_path, upstream, proxies):
    """The lane's base URL keeps DeepSeek's `/anthropic` prefix, here on a loopback port."""
    cfg = _cfg(tmp_path, base_url=f"http://127.0.0.1:{upstream.server_port}/anthropic",
               local=True)
    route = _route(cfg)
    proxy = make_proxy([route], api_key_header=API_KEY_HEADER)
    proxies.append(proxy)
    return proxy


def test_the_proxy_forwards_the_dsh_request_with_the_real_key_only(
    tmp_path, keyed, upstream, proxies
):
    upstream.state.responder = sse_responder(SSE)
    proxy = _loopback_proxy(tmp_path, upstream, proxies)
    status, _, body = send(proxy.port, MESSAGES_PATH, headers=DSH_HEADERS, body=DSH_BODY)
    assert status == 200
    assert body == b"".join(SSE)
    (seen,) = upstream.state.seen
    assert seen.method == "POST"
    assert seen.path == "/anthropic/v1/messages"
    headers = seen.lower()
    assert headers[API_KEY_HEADER] == [FAKE_KEY]
    assert headers["anthropic-version"] == ["2023-06-01"]
    assert "authorization" not in headers
    for _, value in seen.headers:
        assert SLOT not in value
    assert json.loads(seen.body)["max_tokens"] == 256000


def test_the_proxy_meters_the_anthropic_stream(tmp_path, keyed, upstream, proxies):
    upstream.state.responder = sse_responder(SSE)
    proxy = _loopback_proxy(tmp_path, upstream, proxies)
    status, _, _ = send(proxy.port, MESSAGES_PATH, headers=DSH_HEADERS, body=DSH_BODY)
    assert status == 200
    # The reservation (256000) settles to the stream's usage once the reply is done.
    deadline = time.monotonic() + 5
    while proxy.stats()["tokens_used"] != 126 and time.monotonic() < deadline:
        time.sleep(0.02)
    assert proxy.stats()["tokens_used"] == 120 + 1 + 5  # the P1b r2 / P4a Anthropic sum


@pytest.mark.parametrize("method, path", [
    ("POST", "/v1/messages/count_tokens"),
    ("POST", "/v1/messages?beta=true"),
    ("GET", "/v1/models"),
    ("GET", "/models"),
    ("POST", "/v1/files"),
    ("POST", "/v1/messages?key=FAKE-in-query"),
])
def test_the_proxy_denies_every_other_request(tmp_path, keyed, upstream, proxies, method, path):
    proxy = _loopback_proxy(tmp_path, upstream, proxies)
    body = DSH_BODY if method == "POST" else b""
    status, _, _ = send(proxy.port, path, headers=DSH_HEADERS, body=body, method=method)
    assert status == 403
    assert upstream.state.seen == []


@pytest.mark.parametrize("headers", [
    [("x-api-key", FAKE_KEY), ("anthropic-version", "2023-06-01")],
    [("anthropic-version", "2023-06-01")],
    [("x-api-key", SLOT), ("x-api-key", SLOT)],
], ids=["real-key", "no-token", "repeated"])
def test_the_proxy_refuses_a_request_without_exactly_the_slot_token(
    tmp_path, keyed, upstream, proxies, headers
):
    proxy = _loopback_proxy(tmp_path, upstream, proxies)
    status, _, _ = send(proxy.port, MESSAGES_PATH, headers=headers, body=DSH_BODY)
    assert status == 403
    assert upstream.state.seen == []
