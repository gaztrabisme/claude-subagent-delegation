"""BRIDGE-1 fixtures: loopback listeners that behave like an answering or a firewalled bridge,
and the P2 fixtures with the BRIDGE-1 fake `container` (fakes/bridge_container.py) on PATH.

Offline: every socket here is on 127.0.0.1. See SPEC.md.
"""

from __future__ import annotations

import contextlib
import socket
import stat
import struct
import sys
import threading
from pathlib import Path

import pytest

from tests.p2_isolation.conftest import (  # noqa: F401
    FORBIDDEN_TOOLS,
    GOOD,
    HOST_SECRETS,
    TAG,
    TOKEN,
    FakeEnv,
    lock_file,
    make_backend,
    make_cfg,
    new_slot,
    worktree,
)
from tests.p3_driver.conftest import (  # noqa: F401
    lane_env,
    make_lane_settings,
    proxy,
)

REPO = Path(__file__).resolve().parents[2]
CANARY = REPO / "images" / "subagent-canary"
BRIDGE_FAKE = Path(__file__).resolve().parent / "fakes" / "bridge_container.py"

# Listener behaviours. "http*" answer with a status line; the rest are what a firewalled,
# dead or wrong bridge looks like from inside the slot.
ANSWERING = {
    "http403": b"HTTP/1.1 403 Forbidden\r\nContent-Length: 0\r\nConnection: close\r\n\r\n",
    "http401": b"HTTP/1.1 401 Unauthorized\r\nContent-Length: 0\r\nConnection: close\r\n\r\n",
    "http404": b"HTTP/1.0 404 Not Found\r\nContent-Length: 0\r\n\r\n",
    "http503": b"HTTP/1.1 503 Service Unavailable\r\nContent-Length: 0\r\n\r\n",
}
UNREACHABLE = ["eof", "rst", "refused", "hang", "non_http", "truncated"]


class Listener:
    """A 127.0.0.1 TCP listener with one fixed behaviour per accepted connection.

    `received` holds the bytes read from each connection (in accept order); `connections`
    counts accepts. Mode "refused" binds a port and closes it, so nothing listens there.
    """

    def __init__(self, mode: str) -> None:
        self.mode = mode
        self.received: list[bytes] = []
        self.connections = 0
        self._held: list[socket.socket] = []
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.sock.bind(("127.0.0.1", 0))
        self.port = self.sock.getsockname()[1]
        self.address = f"127.0.0.1:{self.port}"
        if mode == "refused":
            self.sock.close()
            self._thread = None
            return
        self.sock.listen(16)
        self.sock.settimeout(0.2)
        self._thread = threading.Thread(target=self._serve, daemon=True)
        self._thread.start()

    def _read_request(self, conn: socket.socket, limit: float = 2.0) -> bytes:
        conn.settimeout(limit)
        data = b""
        try:
            while b"\r\n\r\n" not in data and len(data) < 65536:
                chunk = conn.recv(4096)
                if not chunk:
                    break
                data += chunk
        except OSError:
            pass
        return data

    def _serve(self) -> None:
        while not self._stop.is_set():
            try:
                conn, _ = self.sock.accept()
            except TimeoutError:
                continue
            except OSError:
                return
            with self._lock:
                self.connections += 1
                index = len(self.received)
                self.received.append(b"")
            threading.Thread(target=self._handle, args=(conn, index), daemon=True).start()

    def _handle(self, conn: socket.socket, index: int) -> None:
        mode = self.mode
        try:
            if mode == "eof":
                conn.close()
                return
            if mode == "rst":
                conn.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, struct.pack("ii", 1, 0))
                conn.close()
                return
            if mode == "non_http":
                conn.sendall(b"SSH-2.0-OpenSSH_9.6\r\n")
                data = self._read_request(conn, 1.0)
                with self._lock:
                    self.received[index] = data
                conn.close()
                return
            data = self._read_request(conn)
            with self._lock:
                self.received[index] = data
            if mode == "hang":
                with self._lock:
                    self._held.append(conn)
                return
            if mode == "truncated":
                conn.sendall(b"HTTP/1.1 2")
                conn.close()
                return
            if not data:
                conn.close()
                return
            conn.sendall(ANSWERING[mode])
            conn.close()
        except OSError:
            with contextlib.suppress(OSError):
                conn.close()

    def requests(self) -> list[bytes]:
        with self._lock:
            return [r for r in self.received if r]

    def close(self) -> None:
        self._stop.set()
        with contextlib.suppress(OSError):
            self.sock.close()
        with self._lock:
            held, self._held = self._held, []
        for conn in held:
            with contextlib.suppress(OSError):
                conn.close()
        if self._thread is not None:
            self._thread.join(timeout=2)


@pytest.fixture
def listener():
    made: list[Listener] = []

    def build(mode: str) -> Listener:
        item = Listener(mode)
        made.append(item)
        return item

    yield build
    for item in made:
        item.close()


@pytest.fixture
def fake(tmp_path, monkeypatch) -> FakeEnv:
    """The P2 `fake` fixture, with the BRIDGE-1 wrapper as `container`."""
    root = tmp_path / "fakeroot"
    bin_dir = root / "bin"
    state = root / "state"
    bin_dir.mkdir(parents=True)
    state.mkdir()
    wrapper = bin_dir / "container"
    wrapper.write_text(
        f"#!/bin/sh\nFAKE_CONTAINER_STATE={state} exec {sys.executable} {BRIDGE_FAKE} \"$@\"\n")
    log = root / "forbidden.log"
    for tool in FORBIDDEN_TOOLS:
        shim = bin_dir / tool
        shim.write_text(f"#!/bin/sh\necho \"{tool} $*\" >> {log}\nexit 1\n")
    for path in bin_dir.iterdir():
        path.chmod(path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP)
    monkeypatch.setenv("PATH", f"{bin_dir}:/usr/bin:/bin")
    for name, value in HOST_SECRETS.items():
        monkeypatch.setenv(name, value)
    env = FakeEnv(state, bin_dir, log)
    env.add_image(TAG, GOOD)
    return env


def probes(fake: FakeEnv) -> list[dict]:
    """Every HTTP probe the BRIDGE-1 fake ran for a canary carrying --http."""
    import json

    path = fake.state / "bridge_probe.jsonl"
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text().splitlines() if line.strip()]


def canary_command(call: dict) -> list[str]:
    return list(call["parsed"]["command"])


def flag_values(command: list[str], name: str) -> list[str]:
    return [command[i + 1] for i, tok in enumerate(command) if tok == name and i + 1 < len(command)]
