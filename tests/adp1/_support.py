"""Offline pieces for the ADP-1 / PMD-54 tests: a fake oMLX upstream on loopback whose
replies can be scripted (reply, go silent, drip bytes), a Registry factory for a claude-driver
provider behind the strip_sampling adapter whose children are in-process objects, and a child
that talks HTTP to the relay it was given. Nothing here reaches the real oMLX port."""

from __future__ import annotations

import contextlib
import http.client
import json
import socket
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from subagent.runs import Registry

from ..conftest import MOCK_PORTS, make_settings

MODEL = "adp1-model"
MAX_MODEL_LEN = 65536


class FakeUpstream:
    """An oMLX stand-in. `script` is consulted per POST /v1/messages (0-based):
    "reply" answers at once, "silent" holds the connection open and never answers,
    ("drip", seconds, interval) streams one byte every `interval` for `seconds`
    and then finishes the answer."""

    def __init__(self, script: list[Any] | None = None):
        self.script = list(script or [])
        self.posts = 0
        self.silent_started = threading.Event()
        self._release = threading.Event()
        upstream = self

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
                    self._send(200, json.dumps({"data": [
                        {"id": MODEL, "max_model_len": MAX_MODEL_LEN}]}).encode())
                else:
                    self._send(404, b"{}")

            def do_POST(self):  # noqa: N802
                n = int(self.headers.get("Content-Length") or 0)
                if n:
                    self.rfile.read(n)
                index = upstream.posts
                upstream.posts += 1
                step = upstream.script[index] if index < len(upstream.script) else "reply"
                msg = json.dumps({"id": "m", "type": "message", "role": "assistant",
                                  "model": MODEL, "stop_reason": "end_turn",
                                  "content": [{"type": "text", "text": "ok"}],
                                  "usage": {"input_tokens": 1, "output_tokens": 1}}).encode()
                if step == "silent":
                    upstream.silent_started.set()
                    upstream._release.wait(timeout=120)
                    return
                if isinstance(step, tuple) and step[0] == "drip":
                    _, seconds, interval = step
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.end_headers()
                    end = time.monotonic() + seconds
                    head, tail = msg[:1], msg[1:]
                    self.wfile.write(head)
                    self.wfile.flush()
                    while time.monotonic() < end and not upstream._release.is_set():
                        time.sleep(interval)
                        self.wfile.write(b" ")
                        self.wfile.flush()
                    self.wfile.write(tail)
                    return
                self._send(200, msg)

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
        self._release.set()
        self.server.shutdown()
        self.server.server_close()
        MOCK_PORTS.discard(self.port)


def omlx_provider(upstream_url: str, **extra: Any) -> dict[str, dict[str, Any]]:
    """A claude-driver lane behind the strip_sampling relay, as the owner's omlx lane is."""
    table = {"driver": "claude", "base_url": upstream_url, "model": MODEL, "vendor": "omlx",
             "adapter": "strip_sampling", "local": True, "api_key": "local"}
    table.update(extra)
    return {"omlx": table}


class HttpChild:
    """An in-process stand-in for the Claude CLI: it sends `requests` POSTs to the
    ANTHROPIC_BASE_URL it was given, one at a time, emitting a stream-json event after
    each answer. kill() unblocks a request that is waiting for an answer."""

    def __init__(self, argv: list[str], env: dict[str, str], requests: int = 2):
        self.argv = argv
        self.env = env
        self.base = env["ANTHROPIC_BASE_URL"]
        self.requests = requests
        self.killed = False
        self._sock_lock = threading.Lock()
        self._conn: http.client.HTTPConnection | None = None

    def kill(self) -> None:
        self.killed = True
        with self._sock_lock:
            conn = self._conn
        if conn is not None and conn.sock is not None:
            with contextlib.suppress(OSError):
                conn.sock.shutdown(socket.SHUT_RDWR)

    def _post(self) -> bool:
        parts = urlsplit(self.base)
        conn = http.client.HTTPConnection(parts.hostname, parts.port, timeout=120)
        with self._sock_lock:
            self._conn = conn
        try:
            body = json.dumps({"model": MODEL, "max_tokens": 9, "temperature": 1,
                               "messages": [{"role": "user", "content": "hi"}]})
            conn.request("POST", "/v1/messages", body=body,
                         headers={"content-type": "application/json", "x-api-key": "k"})
            conn.getresponse().read()
            return True
        except (OSError, http.client.HTTPException):
            return False
        finally:
            conn.close()

    def events(self):
        yield {"type": "system", "subtype": "init", "session_id": "sess-1"}
        for _ in range(self.requests):
            if self.killed or not self._post():
                return
            yield {"type": "assistant", "message": {"content": [{"type": "text", "text": "step"}]}}
        yield {"type": "result", "subtype": "success", "is_error": False, "result": "done",
               "session_id": "sess-1", "usage": {"input_tokens": 1, "output_tokens": 1},
               "num_turns": 1}


class HeldChild:
    """A child that does nothing but stay alive until killed; records the relay URL it got."""

    def __init__(self, argv: list[str], env: dict[str, str]):
        self.argv = argv
        self.env = env
        self.base = env.get("ANTHROPIC_BASE_URL", "")
        self.killed = False
        self._gate = threading.Event()

    def events(self):
        yield {"type": "system", "subtype": "init", "session_id": "sess-1"}
        self._gate.wait(timeout=30)

    def kill(self) -> None:
        self.killed = True
        self._gate.set()


_ROUTES: list[tuple[str, Any, list[Any]]] = []


def make_registry(tmp_path: Path, monkeypatch, maker, providers: dict[str, Any],
                  *, start_reaper: bool = False, **core: Any) -> Registry:
    """A Registry whose children come from `maker(argv, env)`; `reg.spawned` lists them.

    Several registries may coexist in one test: a spawn is routed to the registry whose
    root (`tmp_path`) contains the child's working directory."""
    settings = make_settings(tmp_path, providers=providers, **core)
    spawned: list[Any] = []
    _ROUTES[:] = [r for r in _ROUTES if r[0] != str(tmp_path)]
    _ROUTES.append((str(tmp_path), maker, spawned))

    def spawn(argv, env, cwd):
        for root, route_maker, route_list in _ROUTES:
            if str(cwd).startswith(root):
                route_list.append(route_maker(argv, env))
                return route_list[-1]
        raise AssertionError(f"no registry routes cwd {cwd}")

    monkeypatch.setattr("subagent.providers.claude._spawn_claude", spawn)
    reg = Registry(settings, start_reaper=start_reaper)
    reg.spawned = spawned  # type: ignore[attr-defined]
    return reg


def wait_until(predicate, timeout: float = 5.0, step: float = 0.02) -> bool:
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if predicate():
            return True
        time.sleep(step)
    return predicate()


def relay_answers(relay_url: str, timeout: float = 5.0) -> bool:
    """True when a GET /v1/models through the relay reaches the upstream and returns 200."""
    parts = urlsplit(relay_url)
    conn = http.client.HTTPConnection(parts.hostname, parts.port, timeout=timeout)
    try:
        conn.request("GET", "/v1/models")
        return conn.getresponse().status == 200
    except (OSError, http.client.HTTPException):
        return False
    finally:
        conn.close()
