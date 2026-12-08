"""BRIDGE-TLS sections 2 and 5: verification stays on; no request bytes reach a refused peer."""
from __future__ import annotations

import ssl

import pytest

from .conftest import (
    API_SECRET,
    DECLARED,
    HOSTNAME,
    SLOT_TOKEN,
    Resolver,
    make_proxy,
    make_route,
    post,
    running,
)

REFUSED = ["wrong_name", "self_signed", "ip_only", "expired"]


def _assert_refused(up, status: int, body: bytes, proxy_stats: dict[str, int]) -> None:
    up.wait_settled()
    assert status == 502, body
    assert up.state.requests == [], "no request line, header, key or body may reach it"
    assert up.state.handshakes_ok == 0
    assert up.state.tcp_connections >= 1, "the TCP connection still goes to the pinned IP"
    assert API_SECRET.encode() not in body
    assert SLOT_TOKEN.encode() not in body
    # Reservation handling is as today for a failed upstream: settled at the reserved
    # amount, nothing left reserved, the request counted as forwarded.
    assert proxy_stats["requests_forwarded"] == 1
    assert proxy_stats["tokens_used"] == DECLARED


@pytest.mark.parametrize("which", REFUSED)
def test_untrusted_or_wrong_certificate_is_refused(which, tls_upstream_factory, trust_ctx):
    up = tls_upstream_factory(which)
    resolver = Resolver({HOSTNAME: "127.0.0.1"})
    route = make_route(f"https://{HOSTNAME}:{up.port}")
    with running(make_proxy(route, resolver, upstream_ssl_context=trust_ctx)) as proxy:
        status, _, body = post(proxy)
        stats = proxy.stats()
    _assert_refused(up, status, body, stats)


def test_wrong_name_refusal_sent_the_route_hostname_as_sni(tls_upstream_factory, trust_ctx):
    up = tls_upstream_factory("wrong_name")
    resolver = Resolver({HOSTNAME: "127.0.0.1"})
    route = make_route(f"https://{HOSTNAME}:{up.port}")
    with running(make_proxy(route, resolver, upstream_ssl_context=trust_ctx)) as proxy:
        status, _, _ = post(proxy)
    up.wait_settled()
    assert status == 502
    assert up.state.sni == [HOSTNAME]


def test_refused_upstream_does_not_poison_later_requests(tls_upstream_factory, trust_ctx):
    bad = tls_upstream_factory("self_signed")
    good = tls_upstream_factory("good")
    resolver = Resolver({HOSTNAME: "127.0.0.1"})
    with running(
        make_proxy(make_route(f"https://{HOSTNAME}:{bad.port}"), resolver,
                   upstream_ssl_context=trust_ctx)
    ) as p_bad, running(
        make_proxy(make_route(f"https://{HOSTNAME}:{good.port}"), resolver,
                   upstream_ssl_context=trust_ctx)
    ) as p_good:
        assert post(p_bad)[0] == 502
        assert post(p_good)[0] == 200
        assert post(p_bad)[0] == 502
    bad.wait_settled()
    assert bad.state.requests == []
    assert len(good.state.requests) == 1


def test_default_context_does_not_trust_the_test_ca(good_upstream, monkeypatch):
    # Without the seam the proxy uses the system trust store; a private CA is not in it.
    monkeypatch.delenv("SSL_CERT_FILE", raising=False)
    monkeypatch.delenv("SSL_CERT_DIR", raising=False)
    resolver = Resolver({HOSTNAME: "127.0.0.1"})
    route = make_route(f"https://{HOSTNAME}:{good_upstream.port}")
    with running(make_proxy(route, resolver)) as proxy:
        status, _, body = post(proxy)
        stats = proxy.stats()
    _assert_refused(good_upstream, status, body, stats)


def test_verification_turned_off_after_construction_is_still_refused(
    tls_upstream_factory, pki
):
    # A certificate signed by the trusted CA but for another name: it would pass if the
    # proxy honoured a context whose hostname check was switched off after construction.
    up = tls_upstream_factory("wrong_name")
    ctx = ssl.create_default_context(cafile=str(pki.ca_cert))
    resolver = Resolver({HOSTNAME: "127.0.0.1"})
    route = make_route(f"https://{HOSTNAME}:{up.port}")
    proxy = make_proxy(route, resolver, upstream_ssl_context=ctx)
    ctx.check_hostname = False
    with running(proxy):
        status, _, _ = post(proxy)
    up.wait_settled()
    assert status == 502
    assert up.state.requests == []


def test_verify_mode_none_after_construction_is_still_refused(tls_upstream_factory, pki):
    up = tls_upstream_factory("self_signed")
    ctx = ssl.create_default_context(cafile=str(pki.ca_cert))
    resolver = Resolver({HOSTNAME: "127.0.0.1"})
    route = make_route(f"https://{HOSTNAME}:{up.port}")
    proxy = make_proxy(route, resolver, upstream_ssl_context=ctx)
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE
    with running(proxy):
        status, _, _ = post(proxy)
    up.wait_settled()
    assert status == 502
    assert up.state.requests == []
