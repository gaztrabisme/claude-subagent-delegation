"""Offline pieces for ADP-1e: a fake model server that records the headers of every request,
and a smoke runner for a provider named in a throwaway config. Dummy key values only."""

from __future__ import annotations

import io
import json
import threading
from contextlib import redirect_stderr, redirect_stdout
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

from ..adp1d._support import MODEL, load_smoke
from ..conftest import MOCK_PORTS

DUMMY_KEY = "dummy-omlx-key-adp1e-0000"
GPUBOX_KEY = "dummy-gpubox-key-adp1e-1111"
CTX = 65536


class RecordingServer:
    """Serves /v1/models (oMLX or llama.cpp shape) and /v1/messages, and records
    (method, path, lower-cased headers) for every request it receives."""

    def __init__(self, shape: str = "omlx"):
        self.requests: list[dict[str, Any]] = []
        entry = ({"id": MODEL, "max_model_len": CTX} if shape == "omlx"
                 else {"id": MODEL, "meta": {"n_ctx": CTX, "n_ctx_train": 1048576}})
        server = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.0"

            def log_message(self, *_a):
                return

            def _record(self):
                n = int(self.headers.get("Content-Length") or 0)
                if n:
                    self.rfile.read(n)
                server.requests.append({
                    "method": self.command, "path": self.path,
                    "headers": {k.lower(): v for k, v in self.headers.items()}})

            def _send(self, status: int, payload: bytes):
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)

            def do_GET(self):  # noqa: N802
                self._record()
                if self.path.split("?")[0] == "/v1/models":
                    self._send(200, json.dumps({"data": [entry]}).encode())
                elif self.path.split("?")[0] == "/api/status":
                    self._send(200, b'{"status": "ok", "loaded_models": []}')
                else:
                    self._send(200, b"{}")

            def do_POST(self):  # noqa: N802
                self._record()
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

    def carrying(self, secret: str) -> list[dict[str, Any]]:
        """Requests with `secret` in any header value."""
        return [r for r in self.requests
                if any(secret in str(v) for v in r["headers"].values())]


def run_smoke(tmp_path: Path, monkeypatch, provider: str, base_url: str, binary: Path,
              omlx_upstream: str, *, vendor: str, api_key: str) -> tuple[Any, str]:
    """smoke_lanes --provider <provider> on a one-provider config; (exit code, output).
    OMLX_API_KEY is set to DUMMY_KEY and the smoke's oMLX upstream is `omlx_upstream`."""
    smoke = load_smoke()
    monkeypatch.setattr(smoke, "OMLX_UPSTREAM", omlx_upstream)
    monkeypatch.setenv("OMLX_API_KEY", DUMMY_KEY)
    home = tmp_path / "home"
    home.mkdir(exist_ok=True)
    monkeypatch.setenv("HOME", str(home))
    config = tmp_path / "smoke.toml"
    config.write_text(
        f"[providers.{provider}]\n"
        'driver = "claude"\n'
        'isolation = "host"\n'
        f'base_url = "{base_url}"\n'
        f'model = "{MODEL}"\n'
        f'vendor = "{vendor}"\n'
        'adapter = "strip_sampling"\n'
        "local = true\n"
        f'api_key = "{api_key}"\n'
        f'binary = "{binary}"\n')
    out, buf, err = tmp_path / "out", io.StringIO(), io.StringIO()
    code: Any = None
    try:
        with redirect_stdout(buf), redirect_stderr(err):
            code = smoke.main(["--provider", provider, "--config", str(config),
                               "--timeout", "30", "--out", str(out)])
    except SystemExit as exc:
        code = exc.code
    return code, buf.getvalue() + err.getvalue()
