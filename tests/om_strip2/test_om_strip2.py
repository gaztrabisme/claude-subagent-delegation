"""Locked acceptance tests OM-STRIP2 (S157): count_tokens generates nothing, so the oMLX
adapter must forward no max_tokens on it, whether the client sent one (32000 included) or
not; /v1/messages stays pinned to max_model_len. Offline, fake upstream on loopback."""

from __future__ import annotations

import json
import threading
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from subagent import adapter

LIMIT = 65536
MODEL = "m-1"
BASE = {"model": MODEL, "messages": [{"role": "user", "content": "hi"}],
        "system": [{"type": "text", "text": "s"}], "tools": [], "metadata": {"user_id": "u"}}


@pytest.fixture(autouse=True)
def _stop():
    yield
    adapter.shutdown()


@pytest.mark.parametrize("name", ["strip_sampling", "fold_system,strip_sampling",
                                  "strip_sampling,fold_system"])
@pytest.mark.parametrize("sent", [32000, 1, LIMIT, 0, None, "4096", True])
def test_count_tokens_drops_any_client_max_tokens(name, sent):
    body = {**BASE, "max_tokens": sent}
    out = json.loads(adapter.adapt_body(name, "/v1/messages/count_tokens",
                                        json.dumps(body).encode(), LIMIT))
    assert "max_tokens" not in out, out


@pytest.mark.parametrize("path", ["/v1/messages/count_tokens",
                                  "/v1/messages/count_tokens?beta=true"])
def test_count_tokens_without_max_tokens_gets_none_added(path):
    out = json.loads(adapter.adapt_body("strip_sampling", path,
                                        json.dumps(BASE).encode(), LIMIT))
    assert "max_tokens" not in out
    for key in BASE:
        assert out[key] == BASE[key], key


def test_messages_path_is_still_pinned():
    for sent in (32000, None):
        body = dict(BASE) if sent is None else {**BASE, "max_tokens": sent}
        out = json.loads(adapter.adapt_body("strip_sampling", "/v1/messages?beta=true",
                                            json.dumps(body).encode(), LIMIT))
        assert out["max_tokens"] == LIMIT


class _Upstream:
    def __init__(self):
        self.posts: list[tuple[str, dict]] = []
        up = self

        class H(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.0"

            def log_message(self, *_a):
                return

            def _send(self, payload: bytes):
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)

            def do_GET(self):  # noqa: N802
                self._send(json.dumps({"data": [{"id": MODEL, "max_model_len": LIMIT}]}).encode())

            def do_POST(self):  # noqa: N802
                n = int(self.headers.get("Content-Length") or 0)
                up.posts.append((self.path.split("?")[0], json.loads(self.rfile.read(n))))
                self._send(b"{}")

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()


def test_proxy_forwards_no_max_tokens_on_count_tokens_and_pins_messages():
    up = _Upstream()
    try:
        url = adapter.proxy_url("strip_sampling", up.url)
        for path in ("/v1/messages/count_tokens", "/v1/messages"):
            req = urllib.request.Request(url + path, method="POST",
                                         data=json.dumps({**BASE, "max_tokens": 32000}).encode(),
                                         headers={"content-type": "application/json",
                                                  "x-api-key": "k"})
            urllib.request.urlopen(req, timeout=20).read()
        got = dict(up.posts)
        assert "max_tokens" not in got["/v1/messages/count_tokens"]
        assert got["/v1/messages"]["max_tokens"] == LIMIT
    finally:
        up.server.shutdown()
        up.server.server_close()
