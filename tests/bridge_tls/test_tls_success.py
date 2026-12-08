"""BRIDGE-TLS section 1 and 3: pinned IP for TCP, route hostname for SNI and verification."""
from __future__ import annotations

import json

from .conftest import (
    API_SECRET,
    DECLARED,
    HOSTNAME,
    SSE_BODY,
    Resolver,
    header,
    make_proxy,
    make_route,
    post,
    running,
    sse_responder,
)


def test_https_route_with_trusted_cert_for_its_hostname_succeeds(good_upstream, trust_ctx):
    resolver = Resolver({HOSTNAME: "127.0.0.1"})
    route = make_route(f"https://{HOSTNAME}:{good_upstream.port}")
    with running(make_proxy(route, resolver, upstream_ssl_context=trust_ctx)) as proxy:
        status, _, body = post(proxy)
    assert status == 200, body
    assert json.loads(body)["content"][0]["text"] == "hello over tls"
    assert len(good_upstream.state.requests) == 1


def test_tls_uses_the_route_hostname_as_sni(good_upstream, trust_ctx):
    resolver = Resolver({HOSTNAME: "127.0.0.1"})
    route = make_route(f"https://{HOSTNAME}:{good_upstream.port}")
    with running(make_proxy(route, resolver, upstream_ssl_context=trust_ctx)) as proxy:
        status, _, _ = post(proxy)
    assert status == 200
    assert good_upstream.state.sni == [HOSTNAME]


def test_host_header_is_the_original_netloc_and_key_is_injected(good_upstream, trust_ctx):
    resolver = Resolver({HOSTNAME: "127.0.0.1"})
    route = make_route(f"https://{HOSTNAME}:{good_upstream.port}")
    with running(make_proxy(route, resolver, upstream_ssl_context=trust_ctx)) as proxy:
        status, _, _ = post(proxy)
    assert status == 200
    (req,) = good_upstream.state.requests
    assert header(req, "Host") == [f"{HOSTNAME}:{good_upstream.port}"]
    assert header(req, "x-api-key") == [API_SECRET]
    assert req["method"] == "POST"
    assert req["path"] == "/v1/messages"


def test_base_path_of_the_route_is_kept(good_upstream, trust_ctx):
    resolver = Resolver({HOSTNAME: "127.0.0.1"})
    route = make_route(f"https://{HOSTNAME}:{good_upstream.port}/base")
    with running(make_proxy(route, resolver, upstream_ssl_context=trust_ctx)) as proxy:
        status, _, _ = post(proxy)
    assert status == 200
    assert good_upstream.state.requests[0]["path"] == "/base/v1/messages"


def test_resolver_is_called_at_start_only_and_hostname_is_never_resolved_again(
    good_upstream, trust_ctx, no_hostname_dns
):
    resolver = Resolver({HOSTNAME: "127.0.0.1"})
    route = make_route(f"https://{HOSTNAME}:{good_upstream.port}")
    with running(make_proxy(route, resolver, upstream_ssl_context=trust_ctx)) as proxy:
        assert resolver.calls == [HOSTNAME]
        # A later DNS change must not move the connection: the resolver now fails
        # and the system resolver refuses the name (fixture no_hostname_dns).
        resolver.fail = True
        resolver.mapping[HOSTNAME] = "192.0.2.1"
        results = [post(proxy) for _ in range(2)]
    assert [s for s, _, _ in results] == [200, 200]
    assert resolver.calls == [HOSTNAME]
    assert no_hostname_dns == []
    assert len(good_upstream.state.requests) == 2
    assert good_upstream.state.sni == [HOSTNAME, HOSTNAME]


def test_json_metering_is_unchanged_over_tls(good_upstream, trust_ctx):
    resolver = Resolver({HOSTNAME: "127.0.0.1"})
    route = make_route(f"https://{HOSTNAME}:{good_upstream.port}")
    with running(make_proxy(route, resolver, upstream_ssl_context=trust_ctx)) as proxy:
        status, _, body = post(proxy)
        stats = proxy.stats()
    assert status == 200
    assert stats["requests_forwarded"] == 1
    assert stats["requests_denied"] == 0
    assert stats["tokens_used"] == 7  # usage 3 + 4 replaces the reservation of DECLARED
    assert stats["response_bytes"] == len(body)
    assert stats["request_bytes"] > 0


def test_sse_streams_end_to_end_over_tls_with_metering(good_upstream, trust_ctx):
    good_upstream.state.responder = sse_responder
    resolver = Resolver({HOSTNAME: "127.0.0.1"})
    route = make_route(f"https://{HOSTNAME}:{good_upstream.port}")
    with running(make_proxy(route, resolver, upstream_ssl_context=trust_ctx)) as proxy:
        status, headers, body = post(proxy)
        stats = proxy.stats()
    assert status == 200
    assert headers["content-type"].startswith("text/event-stream")
    assert body == SSE_BODY
    assert stats["tokens_used"] == 7  # 2 + 0 from message_start, 5 from message_delta
    assert stats["tokens_used"] != DECLARED
    assert stats["response_bytes"] == len(SSE_BODY)


def test_https_route_with_ip_literal_host_verifies_against_that_ip(
    tls_upstream_factory, trust_ctx
):
    up = tls_upstream_factory("ip_only")
    route = make_route(f"https://127.0.0.1:{up.port}")
    resolver = Resolver({})
    with running(make_proxy(route, resolver, upstream_ssl_context=trust_ctx)) as proxy:
        status, _, _ = post(proxy)
    assert status == 200
    assert resolver.calls == []
    (req,) = up.state.requests
    assert header(req, "Host") == [f"127.0.0.1:{up.port}"]
