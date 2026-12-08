"""P4a2 pin 2: a repeated X-Slot-Token, or a repeated Authorization when bearer_auth is on,
is 403 even when every copy is right (SPEC.md section 2)."""

from __future__ import annotations

import pytest

from .conftest import (
    ANTHROPIC_BODY,
    API_KEY_HEADER,
    SLOT,
    WRONG_SLOT,
    anthropic_route,
    gemini_route,
    make_proxy,
    send,
)

OPTIONS = [None, "x-goog-api-key", "x-api-key"]
OPTION_IDS = ["option-off", "x-goog-api-key", "x-api-key"]

BEARER = f"Bearer {SLOT}"
WRONG_BEARER = f"Bearer {WRONG_SLOT}"

REPEATED_SLOT = [
    pytest.param([("X-Slot-Token", SLOT), ("X-Slot-Token", SLOT)], id="slot-right-twice"),
    pytest.param([("X-Slot-Token", SLOT), ("x-slot-token", SLOT)], id="slot-right-twice-mixed-case"),
    pytest.param([("X-Slot-Token", SLOT), ("X-Slot-Token", WRONG_SLOT)], id="slot-right-then-wrong"),
    pytest.param([("X-Slot-Token", SLOT), ("X-Slot-Token", "")], id="slot-right-then-empty"),
    pytest.param([("X-Slot-Token", SLOT), ("X-Slot-Token", SLOT), ("X-Slot-Token", SLOT)],
                 id="slot-right-three-times"),
]
REPEATED_BEARER = [
    pytest.param([("Authorization", BEARER), ("Authorization", BEARER)], id="bearer-right-twice"),
    pytest.param([("Authorization", BEARER), ("authorization", BEARER)], id="bearer-right-twice-mixed-case"),
    pytest.param([("Authorization", BEARER), ("Authorization", WRONG_BEARER)], id="bearer-right-then-wrong"),
    pytest.param([("Authorization", BEARER), ("Authorization", "")], id="bearer-right-then-empty"),
]


def _proxy(proxies, routes, **kw):
    proxy = make_proxy(routes, **kw)
    proxies.append(proxy)
    return proxy


def _refused(proxy, upstream, headers, **kw) -> None:
    status, _, body = send(proxy.port, headers=headers, **kw)
    assert status == 403
    assert upstream.state.seen == []
    assert SLOT.encode() not in body
    stats = proxy.stats()
    assert stats["requests_forwarded"] == 0
    assert stats["tokens_used"] == 0


@pytest.mark.parametrize("option", OPTIONS, ids=OPTION_IDS)
@pytest.mark.parametrize("headers", REPEATED_SLOT)
def test_repeated_x_slot_token_is_403(proxies, upstream, option, headers):
    proxy = _proxy(proxies, [gemini_route(upstream)], api_key_header=option)
    _refused(proxy, upstream, headers)
    # The same proxy still accepts one copy.
    assert send(proxy.port, headers=[("X-Slot-Token", SLOT)])[0] == 200


@pytest.mark.parametrize("headers", REPEATED_SLOT)
def test_repeated_x_slot_token_is_403_without_bearer_auth(proxies, upstream, headers):
    proxy = _proxy(proxies, [gemini_route(upstream)], api_key_header=None, bearer_auth=False)
    _refused(proxy, upstream, headers)
    assert send(proxy.port, headers=[("X-Slot-Token", SLOT)])[0] == 200


@pytest.mark.parametrize("option", OPTIONS, ids=OPTION_IDS)
@pytest.mark.parametrize("headers", REPEATED_BEARER)
def test_repeated_authorization_is_403_when_bearer_auth_is_on(proxies, upstream, option, headers):
    proxy = _proxy(proxies, [gemini_route(upstream)], api_key_header=option, bearer_auth=True)
    _refused(proxy, upstream, headers)
    assert send(proxy.port, headers=[("Authorization", BEARER)])[0] == 200


@pytest.mark.parametrize("headers", REPEATED_BEARER)
def test_repeated_authorization_is_403_on_the_claude_path(proxies, upstream, headers):
    proxy = _proxy(proxies, [anthropic_route(upstream)], api_key_header=None)
    _refused(proxy, upstream, headers, path="/v1/messages", body=ANTHROPIC_BODY)
    assert send(proxy.port, path="/v1/messages", headers=[("Authorization", BEARER)],
                body=ANTHROPIC_BODY)[0] == 200


@pytest.mark.parametrize("option", OPTIONS, ids=OPTION_IDS)
def test_repeated_x_slot_token_is_not_rescued_by_a_right_bearer(proxies, upstream, option):
    proxy = _proxy(proxies, [gemini_route(upstream)], api_key_header=option)
    _refused(proxy, upstream, [("X-Slot-Token", SLOT), ("X-Slot-Token", SLOT),
                               ("Authorization", BEARER)])


@pytest.mark.parametrize("option", ["x-goog-api-key", "x-api-key"])
def test_repeated_x_slot_token_is_not_rescued_by_a_right_api_key(proxies, upstream, option):
    proxy = _proxy(proxies, [gemini_route(upstream)], api_key_header=option)
    _refused(proxy, upstream, [("X-Slot-Token", SLOT), ("X-Slot-Token", SLOT), (option, SLOT)])
    assert send(proxy.port, headers=[(option, SLOT)])[0] == 200


@pytest.mark.parametrize("option", ["x-goog-api-key", "x-api-key"])
def test_repeated_authorization_is_not_rescued_by_a_right_api_key(proxies, upstream, option):
    proxy = _proxy(proxies, [gemini_route(upstream)], api_key_header=option)
    _refused(proxy, upstream, [("Authorization", BEARER), ("Authorization", BEARER), (option, SLOT)])
    assert send(proxy.port, headers=[(option, SLOT)])[0] == 200


def test_single_copies_of_each_credential_still_work_together(proxies, upstream):
    """One X-Slot-Token plus one Authorization is not a repeat: X-Slot-Token decides (P4a order)."""
    proxy = _proxy(proxies, [gemini_route(upstream)], api_key_header=API_KEY_HEADER)
    status, _, _ = send(proxy.port, headers=[("X-Slot-Token", SLOT), ("Authorization", BEARER)])
    assert status == 200
    assert len(upstream.state.seen) == 1
