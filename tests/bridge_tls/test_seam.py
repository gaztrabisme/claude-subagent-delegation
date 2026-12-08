"""BRIDGE-TLS seam: ``upstream_ssl_context`` supplies trust, never turns verification off."""
from __future__ import annotations

import inspect
import ssl

import pytest

from subagent.bridge_proxy import BridgeProxy

from .conftest import HOSTNAME, Resolver, make_proxy, make_route


def _route():
    return make_route(f"https://{HOSTNAME}:8443")


def test_keyword_exists_and_defaults_to_none():
    param = inspect.signature(BridgeProxy.__init__).parameters["upstream_ssl_context"]
    assert param.kind is inspect.Parameter.KEYWORD_ONLY
    assert param.default is None


def test_default_context_verifies_chain_and_hostname():
    proxy = make_proxy(_route(), Resolver({HOSTNAME: "127.0.0.1"}))
    ctx = proxy.upstream_ssl_context
    assert isinstance(ctx, ssl.SSLContext)
    assert ctx.verify_mode == ssl.CERT_REQUIRED
    assert ctx.check_hostname is True


def test_given_context_is_the_one_exposed(trust_ctx):
    proxy = make_proxy(_route(), Resolver({HOSTNAME: "127.0.0.1"}),
                       upstream_ssl_context=trust_ctx)
    assert proxy.upstream_ssl_context is trust_ctx
    assert trust_ctx.verify_mode == ssl.CERT_REQUIRED and trust_ctx.check_hostname is True


def _cert_none() -> ssl.SSLContext:
    ctx = ssl.create_default_context()
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE
    return ctx


def _no_hostname_check() -> ssl.SSLContext:
    ctx = ssl.create_default_context()
    ctx.check_hostname = False
    return ctx


def _cert_optional() -> ssl.SSLContext:
    ctx = ssl.create_default_context()
    ctx.verify_mode = ssl.CERT_OPTIONAL
    return ctx


def _server_side() -> ssl.SSLContext:
    return ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)


def _unverified_helper() -> ssl.SSLContext:
    return ssl._create_unverified_context()


@pytest.mark.parametrize(
    "factory",
    [_cert_none, _no_hostname_check, _cert_optional, _server_side, _unverified_helper],
    ids=lambda f: f.__name__.lstrip("_"),
)
def test_context_that_does_not_fully_verify_is_refused_at_construction(factory):
    with pytest.raises(ValueError):
        make_proxy(_route(), Resolver({HOSTNAME: "127.0.0.1"}),
                   upstream_ssl_context=factory())


@pytest.mark.parametrize("bad", ["cafile.pem", object(), True])
def test_non_context_value_is_refused_at_construction(bad):
    with pytest.raises((TypeError, ValueError)):
        make_proxy(_route(), Resolver({HOSTNAME: "127.0.0.1"}), upstream_ssl_context=bad)


def test_refused_context_is_refused_even_with_only_http_routes():
    route = make_route("http://plain.test:8080")
    with pytest.raises(ValueError):
        make_proxy(route, Resolver({"plain.test": "127.0.0.1"}),
                   upstream_ssl_context=_cert_none())
