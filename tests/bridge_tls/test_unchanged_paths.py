"""BRIDGE-TLS section 4: http upstreams and the ``upstream_opener`` path behave as before."""
from __future__ import annotations

import http.client

from .conftest import (
    API_SECRET,
    HOSTNAME,
    Resolver,
    header,
    make_proxy,
    make_route,
    post,
    running,
)


def test_http_route_still_connects_to_pinned_ip_in_plaintext(
    plain_upstream, trust_ctx, no_hostname_dns
):
    resolver = Resolver({"plain.test": "127.0.0.1"})
    route = make_route(f"http://plain.test:{plain_upstream.port}")
    with running(make_proxy(route, resolver, upstream_ssl_context=trust_ctx)) as proxy:
        resolver.fail = True
        status, _, _ = post(proxy)
    assert status == 200
    assert resolver.calls == ["plain.test"]
    assert no_hostname_dns == []
    (req,) = plain_upstream.state.requests
    assert header(req, "Host") == [f"plain.test:{plain_upstream.port}"]
    assert header(req, "x-api-key") == [API_SECRET]


def test_http_route_works_without_the_seam(plain_upstream):
    resolver = Resolver({"plain.test": "127.0.0.1"})
    route = make_route(f"http://plain.test:{plain_upstream.port}")
    with running(make_proxy(route, resolver)) as proxy:
        status, _, _ = post(proxy)
    assert status == 200
    assert len(plain_upstream.state.requests) == 1


def test_opener_on_https_route_gets_pinned_ip_and_port_and_is_used_as_is(
    plain_upstream, trust_ctx
):
    calls: list[tuple] = []

    def opener(*args, **kwargs):
        calls.append((args, kwargs))
        return http.client.HTTPConnection("127.0.0.1", plain_upstream.port, timeout=10)

    resolver = Resolver({HOSTNAME: "127.0.0.1"})
    route = make_route(f"https://{HOSTNAME}:9443")
    proxy = make_proxy(route, resolver, upstream_opener=opener, upstream_ssl_context=trust_ctx)
    with running(proxy):
        status, _, _ = post(proxy)
    assert status == 200
    assert calls == [(("127.0.0.1", 9443), {})]
    (req,) = plain_upstream.state.requests
    assert header(req, "Host") == [f"{HOSTNAME}:9443"]


def test_opener_on_https_route_without_the_seam(plain_upstream):
    calls: list[tuple] = []

    def opener(*args, **kwargs):
        calls.append((args, kwargs))
        return http.client.HTTPConnection("127.0.0.1", plain_upstream.port, timeout=10)

    resolver = Resolver({HOSTNAME: "127.0.0.1"})
    route = make_route(f"https://{HOSTNAME}")
    with running(make_proxy(route, resolver, upstream_opener=opener)) as proxy:
        status, _, _ = post(proxy)
    assert status == 200
    assert calls == [(("127.0.0.1", 443), {})]
