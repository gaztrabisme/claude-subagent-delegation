"""P4a pins 7 and 8: the claude Bearer path does not regress, and `vm.bridge_proxy` passes
`api_key_header` through (SPEC.md sections 7 and 8)."""

from __future__ import annotations

import pytest

from .conftest import (
    API_KEY_HEADER,
    FAKE_ANTHROPIC_KEY,
    FAKE_GEMINI_KEY,
    GEMINI_PATH,
    TOKEN,
    anthropic_route,
    gemini_route,
    new_slot,
    send,
)

CAPS = {"max_request_bytes": 1 << 20, "max_response_bytes": 1 << 20, "max_requests": 20,
        "max_tokens": 1_000_000}


def _started(backend, vm, routes, **extra):
    proxy = backend.bridge_proxy(vm, routes, **CAPS, **extra)
    proxy.bind_host, proxy.bind_port = "127.0.0.1", 0  # test-only: the gateway is not a real interface
    proxy.allowed_sources.append("127.0.0.1/32")
    proxy.start()
    return proxy


@pytest.mark.parametrize("extra", [{}, {"api_key_header": "x-goog-api-key"}], ids=["option-off", "option-on"])
def test_claude_bearer_request_reaches_upstream_with_the_real_key(backend, worktree, upstream, extra):
    vm = new_slot(backend, worktree)
    proxy = _started(backend, vm, [anthropic_route(upstream)], **extra)
    try:
        status, _, _ = send(proxy.port, path="/v1/messages",
                            headers=[("Authorization", f"Bearer {TOKEN}")])
        assert status == 200
        (seen,) = upstream.state.seen
        assert seen.path == "/v1/messages"
        lower = seen.lower()
        assert lower["x-api-key"] == [FAKE_ANTHROPIC_KEY]
        assert "authorization" not in lower and "x-slot-token" not in lower
        assert API_KEY_HEADER not in lower
        assert TOKEN not in str(seen.headers)
    finally:
        proxy.stop()


@pytest.mark.parametrize("extra", [{}, {"api_key_header": "x-goog-api-key"}], ids=["option-off", "option-on"])
@pytest.mark.parametrize("headers", [
    [],
    [("Authorization", "Bearer wrong-token-0123456789")],
    [("Authorization", f"Basic {TOKEN}")],
    [("X-Slot-Token", "wrong-token-0123456789"), ("Authorization", f"Bearer {TOKEN}")],
    [("x-api-key", TOKEN)],
])
def test_claude_path_refusals_are_unchanged(backend, worktree, upstream, extra, headers):
    vm = new_slot(backend, worktree)
    proxy = _started(backend, vm, [anthropic_route(upstream)], **extra)
    try:
        assert send(proxy.port, path="/v1/messages", headers=headers)[0] == 403
        assert upstream.state.seen == []
    finally:
        proxy.stop()


def test_claude_x_slot_token_and_route_prefix_still_work(backend, worktree, upstream):
    vm = new_slot(backend, worktree)
    proxy = _started(backend, vm, [anthropic_route(upstream)], api_key_header="x-goog-api-key")
    try:
        assert send(proxy.port, path="/anthropic/v1/messages", headers=[("X-Slot-Token", TOKEN)])[0] == 200
        assert upstream.state.seen[-1].path == "/v1/messages"
    finally:
        proxy.stop()


def test_backend_passes_api_key_header_through(backend, worktree, upstream):
    vm = new_slot(backend, worktree)
    proxy = backend.bridge_proxy(vm, [gemini_route(upstream)], api_key_header="x-goog-api-key", **CAPS)
    assert proxy.api_key_header == "x-goog-api-key"
    assert proxy.bearer_auth is True
    assert proxy.default_route == "gemini"
    assert proxy.slot_token == TOKEN


def test_backend_leaves_api_key_header_off_by_default(backend, worktree, upstream):
    vm = new_slot(backend, worktree)
    proxy = backend.bridge_proxy(vm, [gemini_route(upstream)], **CAPS)
    assert proxy.api_key_header is None


def test_backend_proxy_takes_the_slot_token_in_the_api_key_header(backend, worktree, upstream):
    vm = new_slot(backend, worktree)
    proxy = _started(backend, vm, [gemini_route(upstream)], api_key_header="x-goog-api-key")
    try:
        status, _, body = send(proxy.port, path=GEMINI_PATH, headers=[(API_KEY_HEADER, TOKEN)])
        assert status == 200
        (seen,) = upstream.state.seen
        assert seen.path == GEMINI_PATH
        assert seen.lower()[API_KEY_HEADER] == [FAKE_GEMINI_KEY]
        assert TOKEN not in str(seen.headers)
        assert FAKE_GEMINI_KEY.encode() not in body
    finally:
        proxy.stop()


def test_backend_proxy_without_the_option_refuses_the_api_key_header(backend, worktree, upstream):
    vm = new_slot(backend, worktree)
    proxy = _started(backend, vm, [gemini_route(upstream)])
    try:
        assert send(proxy.port, path=GEMINI_PATH, headers=[(API_KEY_HEADER, TOKEN)])[0] == 403
        assert upstream.state.seen == []
    finally:
        proxy.stop()
