"""The slot token is validated, and a real worker request authenticates the way Claude sends it.

Claude Code sends ANTHROPIC_AUTH_TOKEN as `Authorization: Bearer <token>` and calls
`<ANTHROPIC_BASE_URL>/v1/messages`. The r1 tests fix ANTHROPIC_BASE_URL at
`http://<gateway>:<port>` (no route prefix) and forbid new env names, so the proxy built by
`backend.bridge_proxy` must accept the Bearer token and map unprefixed paths to its one route.
A BridgeProxy built directly keeps its P1b behaviour.
"""

from __future__ import annotations

import http.client
import http.server
import threading

import pytest

from subagent.bridge_proxy import BridgeProxy, Route
from subagent.vm import SpawnRefused

from .conftest import TOKEN, new_slot

REAL_KEY = "real-upstream-" + "key-0001"


@pytest.mark.parametrize("token", [
    "", " ", "short", "0123456789abcde", "has space in the token 12345", "tab\ttoken-0123456789abcdef",
    "newline\ntoken-0123456789abcd", "nul\x00token-0123456789abcd", "é" * 20, 5, None,
])
def test_bad_tokens_are_refused_before_anything_is_created(backend, fake, worktree, token):
    with pytest.raises(SpawnRefused) as err:
        backend.create(1, worktree, slot_token=token)
    assert err.value.reason == "token_invalid"
    assert fake.subs("network create", "volume create") == []


def test_a_sixteen_character_token_is_accepted(backend, worktree):
    vm = backend.create(1, worktree, slot_token="0123456789abcdef")
    backend.destroy(vm)


def test_session_validates_the_token_too(backend, fake, worktree):
    with pytest.raises(SpawnRefused) as err, backend.session(1, worktree, slot_token=""):
        pass
    assert err.value.reason == "token_invalid"
    assert fake.resources() == {"networks": [], "volumes": [], "containers": []}


def test_worker_env_still_carries_only_the_auth_token_not_an_api_key(backend, worktree, fake):
    vm = new_slot(backend, worktree)
    backend.run(vm, ["true"])
    env = dict(e.split("=", 1) for e in fake.worker_runs()[0]["parsed"]["env"])
    assert env["ANTHROPIC_AUTH_TOKEN"] == TOKEN
    assert "ANTHROPIC_API_KEY" not in env and "ANTHROPIC_CUSTOM_HEADERS" not in env


class Upstream(http.server.ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self):
        self.seen: list[tuple[str, list[tuple[str, str]]]] = []
        super().__init__(("127.0.0.1", 0), self.Handler)

    class Handler(http.server.BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_POST(self):
            length = int(self.headers.get("Content-Length") or 0)
            self.rfile.read(length)
            self.server.seen.append((self.path, list(self.headers.items())))
            body = b"{}"
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)


@pytest.fixture
def upstream():
    server = Upstream()
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield server
    server.shutdown()
    server.server_close()
    thread.join(timeout=2)


def route(upstream, name="api"):
    return Route(name=name, upstream_base=f"http://127.0.0.1:{upstream.server_port}",
                 allow=[("POST", r"/v1/messages", set())],
                 inject_headers={"x-api-key": REAL_KEY}, local=True, default_max_tokens=1)


def caps():
    return {"max_request_bytes": 4096, "max_response_bytes": 4096, "max_requests": 20,
            "max_tokens": 10_000}


def started(backend, vm, routes, **extra):
    proxy = backend.bridge_proxy(vm, routes, **caps(), **extra)
    proxy.bind_host, proxy.bind_port = "127.0.0.1", 0  # test-only: the gateway is not a real interface
    proxy.allowed_sources.append("127.0.0.1/32")
    proxy.start()
    return proxy


def post(proxy, path, headers):
    conn = http.client.HTTPConnection("127.0.0.1", proxy.port, timeout=5)
    try:
        conn.request("POST", path, body=b'{"ping": 1}', headers=headers)
        resp = conn.getresponse()
        resp.read()
        return resp.status
    finally:
        conn.close()


def test_bridge_proxy_from_the_backend_enables_bearer_and_a_default_route(
        backend, worktree, upstream):
    vm = new_slot(backend, worktree)
    one = backend.bridge_proxy(vm, [route(upstream)], **caps())
    assert one.bearer_auth is True and one.default_route == "api"
    two = backend.bridge_proxy(vm, [route(upstream), route(upstream, "other")], **caps())
    assert two.bearer_auth is True and two.default_route is None
    chosen = backend.bridge_proxy(vm, [route(upstream), route(upstream, "other")],
                                  default_route="other", **caps())
    assert chosen.default_route == "other"


def test_a_claude_style_request_authenticates_and_reaches_upstream_with_the_real_key(
        backend, worktree, upstream):
    vm = new_slot(backend, worktree)
    proxy = started(backend, vm, [route(upstream)])
    try:
        status = post(proxy, "/v1/messages", {"Authorization": f"Bearer {TOKEN}"})
        assert status == 200
        path, headers = upstream.seen[-1]
        lower = {k.lower(): v for k, v in headers}
        assert path == "/v1/messages"
        assert lower["x-api-key"] == REAL_KEY
        assert "authorization" not in lower and "x-slot-token" not in lower
        assert TOKEN not in str(headers)
    finally:
        proxy.stop()


def test_the_explicit_route_prefix_and_x_slot_token_still_work(backend, worktree, upstream):
    vm = new_slot(backend, worktree)
    proxy = started(backend, vm, [route(upstream)])
    try:
        assert post(proxy, "/api/v1/messages", {"X-Slot-Token": TOKEN}) == 200
        assert upstream.seen[-1][0] == "/v1/messages"
    finally:
        proxy.stop()


@pytest.mark.parametrize("headers", [
    {}, {"Authorization": "Bearer wrong-token-0123456789"}, {"Authorization": "Bearer "},
    {"Authorization": f"Basic {TOKEN}"}, {"Authorization": TOKEN},
    {"X-Slot-Token": "wrong-token-0123456789", "Authorization": f"Bearer {TOKEN}"},
    {"x-api-key": TOKEN},
])
def test_everything_else_is_forbidden(backend, worktree, upstream, headers):
    vm = new_slot(backend, worktree)
    proxy = started(backend, vm, [route(upstream)])
    try:
        assert post(proxy, "/v1/messages", headers) == 403
        assert upstream.seen == []
    finally:
        proxy.stop()


def test_a_bearer_token_from_another_slot_is_forbidden(backend, worktree, upstream, tmp_path):
    vm = new_slot(backend, worktree)
    proxy = started(backend, vm, [route(upstream)])
    try:
        assert post(proxy, "/v1/messages", {"Authorization": "Bearer other-slot-token-0123456789"}) == 403
    finally:
        proxy.stop()


def test_a_proxy_built_directly_keeps_the_p1b_behaviour(upstream):
    proxy = BridgeProxy([route(upstream)], bind_host="127.0.0.1", bind_port=0, slot_token=TOKEN,
                        allowed_sources=["127.0.0.1/32"], max_request_bytes=4096,
                        max_response_bytes=4096, max_requests=20, max_tokens=10_000)
    proxy.start()
    try:
        assert post(proxy, "/api/v1/messages", {"Authorization": f"Bearer {TOKEN}"}) == 403
        assert post(proxy, "/v1/messages", {"X-Slot-Token": TOKEN}) == 404
        assert post(proxy, "/api/v1/messages", {"X-Slot-Token": TOKEN}) == 200
    finally:
        proxy.stop()
