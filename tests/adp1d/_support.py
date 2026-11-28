"""Offline pieces for the ADP-1d tests: a fake model server whose /v1/models entries are chosen
by the test (oMLX shape, llama.cpp shape, malformed), and helpers to post a request through an
`AdapterProxy` and read back what the upstream received. Loopback only."""

from __future__ import annotations

import http.client
import importlib.util
import json
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from ..conftest import MOCK_PORTS

ROOT = Path(__file__).resolve().parents[2]
MODEL = "adp1-model"  # the id ..adp1._support.HttpChild asks for
N_CTX = 65536
N_CTX_TRAIN = 1048576


def omlx_entry(max_model_len: int = 32768, model: str = MODEL) -> dict[str, Any]:
    return {"id": model, "max_model_len": max_model_len}


def llama_entry(n_ctx: Any = N_CTX, n_ctx_train: Any = N_CTX_TRAIN,
                model: str = MODEL) -> dict[str, Any]:
    """llama.cpp's /v1/models entry: no max_model_len, sizes under `meta`."""
    return {"id": model, "object": "model", "owned_by": "llamacpp",
            "meta": {"n_ctx": n_ctx, "n_ctx_train": n_ctx_train, "n_vocab": 151936}}


class ModelServer:
    """Serves /v1/models with `entries` and records every POST /v1/messages body."""

    def __init__(self, entries: list[dict[str, Any]]):
        self.entries = entries
        self.posts: list[dict[str, Any]] = []
        server = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.0"

            def log_message(self, *_a):
                return

            def _send(self, status: int, payload: bytes):
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)

            def do_GET(self):  # noqa: N802
                if self.path.split("?")[0] == "/v1/models":
                    self._send(200, json.dumps({"object": "list",
                                                "data": server.entries}).encode())
                else:
                    self._send(404, b"{}")

            def do_POST(self):  # noqa: N802
                n = int(self.headers.get("Content-Length") or 0)
                raw = self.rfile.read(n) if n else b""
                try:
                    body = json.loads(raw)
                except ValueError:
                    body = {}
                server.posts.append(body)
                self._send(200, json.dumps({
                    "id": "m", "type": "message", "role": "assistant", "model": MODEL,
                    "stop_reason": "end_turn", "content": [{"type": "text", "text": "ok"}],
                    "usage": {"input_tokens": 1, "output_tokens": 1}}).encode())

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.server.daemon_threads = True
        self.port = self.server.server_address[1]
        self.url = f"http://127.0.0.1:{self.port}"
        MOCK_PORTS.add(self.port)
        self._thread = threading.Thread(target=self.server.serve_forever, daemon=True)

    def __enter__(self):
        self._thread.start()
        return self

    def __exit__(self, *_exc):
        self.server.shutdown()
        self.server.server_close()
        MOCK_PORTS.discard(self.port)


def post_messages(proxy_url: str, model: str = MODEL, **extra: Any) -> int:
    """POST /v1/messages through the proxy with generation fields set; the HTTP status."""
    parts = urlsplit(proxy_url)
    conn = http.client.HTTPConnection(parts.hostname, parts.port, timeout=10)
    try:
        body = {"model": model, "max_tokens": 9, "temperature": 1, "top_p": 0.9,
                "messages": [{"role": "user", "content": "hi"}], **extra}
        conn.request("POST", "/v1/messages", body=json.dumps(body),
                     headers={"content-type": "application/json", "x-api-key": "k"})
        resp = conn.getresponse()
        resp.read()
        return resp.status
    finally:
        conn.close()


def load_smoke():
    """scripts/smoke_lanes.py as a module (as tests/omlx_pin does)."""
    scripts = ROOT / "scripts"
    if str(scripts) not in sys.path:
        sys.path.insert(0, str(scripts))
    spec = importlib.util.spec_from_file_location("adp1d_smoke_lanes", scripts / "smoke_lanes.py")
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod
