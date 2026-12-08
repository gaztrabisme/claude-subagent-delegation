"""P4a pin 1: the slot token in the opt-in api-key header (SPEC.md section 1)."""

from __future__ import annotations

import hmac

import pytest

from subagent.bridge_proxy import BridgeProxy

from .conftest import (
    API_KEY_HEADER,
    SLOT,
    WRONG_SLOT,
    gemini_route,
    make_proxy,
    send,
)


def _proxy(proxies, upstream, **kw):
    proxy = make_proxy([gemini_route(upstream)], **kw)
    proxies.append(proxy)
    return proxy


def test_option_is_off_by_default(upstream):
    proxy = make_proxy([gemini_route(upstream)], api_key_header=None, start=False)
    assert proxy.api_key_header is None


def test_option_value_is_kept(upstream):
    proxy = make_proxy([gemini_route(upstream)], start=False)
    assert proxy.api_key_header == "x-goog-api-key"


@pytest.mark.parametrize("bad", ["authorization", "Authorization", "x-slot-token", "host", "cookie"])
def test_option_refuses_a_header_that_already_means_something_else(upstream, bad):
    with pytest.raises(ValueError):
        make_proxy([gemini_route(upstream)], api_key_header=bad, start=False)


@pytest.mark.parametrize("name", ["x-goog-api-key", "X-Goog-Api-Key"])
def test_slot_token_in_api_key_header_is_accepted_when_on(proxies, upstream, name):
    proxy = _proxy(proxies, upstream)
    status, _, _ = send(proxy.port, headers=[(name, SLOT)])
    assert status == 200
    assert len(upstream.state.seen) == 1


def test_api_key_header_auth_does_not_need_bearer_auth(proxies, upstream):
    proxy = _proxy(proxies, upstream, bearer_auth=False)
    status, _, _ = send(proxy.port, headers=[(API_KEY_HEADER, SLOT)])
    assert status == 200


def test_slot_token_in_api_key_header_is_403_when_off(proxies, upstream):
    proxy = _proxy(proxies, upstream, api_key_header=None)
    status, _, _ = send(proxy.port, headers=[(API_KEY_HEADER, SLOT)])
    assert status == 403
    assert upstream.state.seen == []
    # Control: the same proxy still takes the slot token the old ways.
    assert send(proxy.port, headers=[("X-Slot-Token", SLOT)])[0] == 200
    assert send(proxy.port, headers=[("Authorization", f"Bearer {SLOT}")])[0] == 200


@pytest.mark.parametrize("headers", [
    pytest.param([], id="absent"),
    pytest.param([(API_KEY_HEADER, "")], id="empty"),
    pytest.param([(API_KEY_HEADER, WRONG_SLOT)], id="wrong-same-length"),
    pytest.param([(API_KEY_HEADER, "short")], id="wrong-short"),
    pytest.param([(API_KEY_HEADER, SLOT + "x")], id="token-plus-suffix"),
    pytest.param([(API_KEY_HEADER, SLOT[:-1])], id="token-prefix"),
    pytest.param([(API_KEY_HEADER, f"Bearer {SLOT}")], id="bearer-scheme-in-api-key"),
    pytest.param([(API_KEY_HEADER, SLOT), (API_KEY_HEADER, SLOT)], id="duplicated-same"),
    pytest.param([(API_KEY_HEADER, SLOT), (API_KEY_HEADER, WRONG_SLOT)], id="duplicated-right-first"),
    pytest.param([(API_KEY_HEADER, WRONG_SLOT), (API_KEY_HEADER, SLOT)], id="duplicated-wrong-first"),
    pytest.param([("x-api-key", SLOT)], id="other-api-key-header"),
    pytest.param([("x-goog-api-key-extra", SLOT)], id="lookalike-header-name"),
])
def test_absent_wrong_or_duplicated_api_key_header_is_403(proxies, upstream, headers):
    proxy = _proxy(proxies, upstream)
    status, _, _ = send(proxy.port, headers=headers)
    assert status == 403
    assert upstream.state.seen == []
    assert proxy.stats()["requests_denied"] >= 1


def test_query_key_is_not_an_auth_channel(proxies, upstream):
    proxy = _proxy(proxies, upstream)
    status, _, _ = send(proxy.port, path=f"/v1beta/models/gemini-3.6-flash:streamGenerateContent?alt=sse&key={SLOT}")
    assert status == 403
    assert upstream.state.seen == []


def test_order_x_slot_token_decides_first(proxies, upstream):
    """A present X-Slot-Token is the credential; a right api-key header does not rescue a wrong one."""
    proxy = _proxy(proxies, upstream)
    status, _, _ = send(proxy.port, headers=[("X-Slot-Token", WRONG_SLOT), (API_KEY_HEADER, SLOT)])
    assert status == 403
    assert upstream.state.seen == []
    status, _, _ = send(proxy.port, headers=[("X-Slot-Token", SLOT)])
    assert status == 200


def test_order_bearer_decides_before_api_key_header(proxies, upstream):
    proxy = _proxy(proxies, upstream)
    status, _, _ = send(proxy.port, headers=[("Authorization", f"Bearer {WRONG_SLOT}"), (API_KEY_HEADER, SLOT)])
    assert status == 403
    assert upstream.state.seen == []
    status, _, _ = send(proxy.port, headers=[("Authorization", f"Bearer {SLOT}")])
    assert status == 200


def test_api_key_header_auth_still_checks_the_source_address(proxies, upstream):
    proxy = _proxy(proxies, upstream, allowed_sources=["10.77.8.0/24"])
    status, _, _ = send(proxy.port, headers=[(API_KEY_HEADER, SLOT)])
    assert status == 403
    assert upstream.state.seen == []


def test_api_key_header_is_compared_with_hmac_compare_digest(proxies, upstream, monkeypatch):
    seen: list[tuple[bytes, bytes]] = []
    real = hmac.compare_digest

    def spy(a, b):
        norm = [x.encode() if isinstance(x, str) else bytes(x) for x in (a, b)]
        seen.append((norm[0], norm[1]))
        return real(a, b)

    monkeypatch.setattr(hmac, "compare_digest", spy)
    proxy = _proxy(proxies, upstream)
    assert send(proxy.port, headers=[(API_KEY_HEADER, WRONG_SLOT)])[0] == 403
    pair = {WRONG_SLOT.encode(), SLOT.encode()}
    assert any({a, b} == pair for a, b in seen), "the api-key header value was not compared in constant time"


def test_constructor_accepts_api_key_header_keyword(upstream):
    proxy = BridgeProxy(
        [gemini_route(upstream)], slot_token=SLOT, allowed_sources=["127.0.0.1/32"],
        max_request_bytes=1024, max_response_bytes=1024, max_requests=1, max_tokens=10_000,
        api_key_header="x-goog-api-key",
    )
    assert proxy.api_key_header == "x-goog-api-key"
    assert proxy.bearer_auth is False
