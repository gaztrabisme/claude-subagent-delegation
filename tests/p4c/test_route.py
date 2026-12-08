"""The antigravity route: one Gemini generate path, the real key injected host-side as
x-goog-api-key, checked against the real BridgeProxy on loopback (SPEC section 3)."""

from __future__ import annotations

import dataclasses
import re

import pytest

from subagent.bridge_proxy import Route
from tests.conftest import make_settings

from .conftest import (
    API_KEY_HEADER,
    FAKE_KEY,
    GEMINI_BASE,
    GEMINI_BODY,
    GEMINI_PATH,
    KEY_ENV,
    SLOT,
    agy_table,
    make_proxy,
    send,
)

NAME = "gem"


def _cfg(tmp_path, **over):
    settings = make_settings(tmp_path, providers={NAME: agy_table(**over)})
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


def test_the_route_is_one_gemini_route_with_the_key_in_x_goog_api_key(tmp_path, keyed):
    cfg = _cfg(tmp_path)
    route = _route(cfg)
    assert isinstance(route, Route)
    assert route.name == "gemini"
    assert route.upstream_base == GEMINI_BASE
    assert route.inject_headers == {API_KEY_HEADER: FAKE_KEY}
    assert route.local is False


def test_the_allowlist_is_exactly_one_post_path_with_only_alt(tmp_path, keyed):
    route = _route(_cfg(tmp_path))
    assert len(route.allow) == 1
    method, _, keys = route.allow[0]
    assert method.upper() == "POST"
    assert set(keys) == {"alt"}


@pytest.mark.parametrize("model", [
    "gemini-3.6-flash", "gemini-3.1-pro-preview", "gemini-4-neon", "gemini-2.5-flash-lite",
])
def test_the_spike_generate_path_is_allowed(tmp_path, keyed, model):
    route = _route(_cfg(tmp_path))
    path = f"/v1beta/models/{model}:streamGenerateContent"
    assert _allowed(route, "POST", path, {"alt"})
    assert _allowed(route, "POST", path, set())


@pytest.mark.parametrize("method, path", [
    ("GET", "/v1beta/models/gemini-3.6-flash:streamGenerateContent"),
    ("POST", "/v1beta/models/gemini-3.6-flash:generateContent"),
    ("POST", "/v1beta/models/gemini-3.6-flash:countTokens"),
    ("GET", "/v1beta/models"),
    ("GET", "/v1beta/models/gemini-3.6-flash"),
    ("POST", "/v1/models/gemini-3.6-flash:streamGenerateContent"),
    ("POST", "/v1beta/tunedModels/x:streamGenerateContent"),
    ("POST", "/v1beta/models/a/b:streamGenerateContent"),
    ("POST", "/v1beta/models/:streamGenerateContent"),
    ("POST", "/v1beta/models/x:streamGenerateContent/extra"),
    ("POST", "/v1beta/models/x y:streamGenerateContent"),
    ("POST", "/v1beta/models/x\n:streamGenerateContent"),
    ("POST", "/v1beta/files"),
    ("POST", "/upload/v1beta/files"),
    ("POST", "/v1beta/cachedContents"),
    ("POST", "/"),
])
def test_every_other_path_is_denied(tmp_path, keyed, method, path):
    route = _route(_cfg(tmp_path))
    assert not _allowed(route, method, path, {"alt"})


@pytest.mark.parametrize("query", [{"key"}, {"alt", "key"}, {"alt", "uploadType"}])
def test_a_query_key_other_than_alt_is_denied(tmp_path, keyed, query):
    route = _route(_cfg(tmp_path))
    assert not _allowed(route, "POST", "/v1beta/models/gemini-3.6-flash:streamGenerateContent",
                        query)


def test_the_route_sets_a_default_token_cap(tmp_path, keyed):
    route = _route(_cfg(tmp_path))
    cap = route.default_max_tokens
    assert isinstance(cap, int) and not isinstance(cap, bool) and cap > 0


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
    cfg = _cfg(tmp_path, base_url=f"http://127.0.0.1:{upstream.server_port}", local=True)
    route = _route(cfg)
    proxy = make_proxy([route], api_key_header=API_KEY_HEADER)
    proxies.append(proxy)
    return proxy


def test_the_proxy_forwards_the_spike_request_with_the_real_key_only(
    tmp_path, keyed, upstream, proxies
):
    proxy = _loopback_proxy(tmp_path, upstream, proxies)
    status, _, _ = send(proxy.port, GEMINI_PATH, headers=[(API_KEY_HEADER, SLOT)],
                        body=GEMINI_BODY)
    assert status == 200
    (seen,) = upstream.state.seen
    assert seen.method == "POST"
    assert seen.path == GEMINI_PATH
    headers = seen.lower()
    assert headers[API_KEY_HEADER] == [FAKE_KEY]
    assert "authorization" not in headers
    for _, value in seen.headers:
        assert SLOT not in value


@pytest.mark.parametrize("method, path", [
    ("POST", "/v1beta/models/gemini-3.6-flash:generateContent?alt=sse"),
    ("POST", "/v1beta/models/gemini-3.6-flash:countTokens"),
    ("GET", "/v1beta/models"),
    ("POST", GEMINI_PATH + "&key=FAKE-in-query"),
    ("POST", "/v1beta/models/gemini-3.6-flash:streamGenerateContent?key=FAKE-in-query"),
])
def test_the_proxy_denies_every_other_request(tmp_path, keyed, upstream, proxies, method, path):
    proxy = _loopback_proxy(tmp_path, upstream, proxies)
    body = GEMINI_BODY if method == "POST" else b""
    status, _, _ = send(proxy.port, path, headers=[(API_KEY_HEADER, SLOT)], body=body,
                        method=method)
    assert status == 403
    assert upstream.state.seen == []


def test_the_proxy_refuses_the_real_key_presented_by_the_worker(
    tmp_path, keyed, upstream, proxies
):
    proxy = _loopback_proxy(tmp_path, upstream, proxies)
    status, _, _ = send(proxy.port, GEMINI_PATH, headers=[(API_KEY_HEADER, FAKE_KEY)])
    assert status == 403
    assert upstream.state.seen == []
