"""Slot-gateway CONNECT proxy for a token-copy login lane (v2.1, agy/Gemini).

The worker holds a vendor login of its own (copied from a per-lane volume), so this proxy
injects nothing and never sees plaintext: it only decides which TLS tunnels may open. It binds
the slot gateway, accepts clients from the slot subnet only, allows `CONNECT host:443` for an
exact host list, resolves each host itself and dials only public addresses (no rebinding to a
host or LAN service). Every other request is refused with 403.
"""

from __future__ import annotations

import contextlib
import ipaddress
import logging
import select
import socket
import socketserver
import threading
from collections.abc import Callable, Sequence

_log = logging.getLogger("subagent.login_egress")

_MAX_HEADER = 16 * 1024
_IDLE_SECONDS = 300


def _resolve(host: str) -> list[str]:
    return [info[4][0] for info in socket.getaddrinfo(host, 443, type=socket.SOCK_STREAM)]


def _connect(address: str, port: int) -> socket.socket:
    return socket.create_connection((address, port), timeout=15)


_MAX_HELLO = 16 * 1024 + 5  # one TLS record: 5-byte header + at most 2^14 bytes


def _read_client_hello(client: socket.socket, early: bytes) -> bytes | None:
    """The first TLS record from the worker, complete, or None if it is not one."""
    data = early
    while len(data) < 5:
        chunk = client.recv(4096)
        if not chunk:
            return None
        data += chunk
    if data[0] != 0x16 or data[1] != 0x03:
        return None
    length = int.from_bytes(data[3:5], "big")
    if length < 4 or length + 5 > _MAX_HELLO:
        return None
    while len(data) < length + 5:
        chunk = client.recv(4096)
        if not chunk:
            return None
        data += chunk
    return data


def client_hello_sni(record: bytes) -> str | None:
    """The server name in a ClientHello that fits in one TLS record, or None.

    Fail closed: anything malformed, a handshake that continues past the record, or a
    ClientHello without exactly one host_name entry gives None.
    """
    try:
        length = int.from_bytes(record[3:5], "big")
        body = record[5:5 + length]
        if len(body) != length or body[0] != 0x01:
            return None
        hs_len = int.from_bytes(body[1:4], "big")
        hello = body[4:4 + hs_len]
        if len(hello) != hs_len:
            return None  # the ClientHello spans more than one record
        pos = 2 + 32  # client_version, random
        pos += 1 + hello[pos]  # session id
        pos += 2 + int.from_bytes(hello[pos:pos + 2], "big")  # cipher suites
        pos += 1 + hello[pos]  # compression methods
        ext_end = pos + 2 + int.from_bytes(hello[pos:pos + 2], "big")
        if ext_end != len(hello):
            return None
        pos += 2
        names: list[str] = []
        while pos < ext_end:
            ext_type = int.from_bytes(hello[pos:pos + 2], "big")
            ext_len = int.from_bytes(hello[pos + 2:pos + 4], "big")
            ext = hello[pos + 4:pos + 4 + ext_len]
            if len(ext) != ext_len:
                return None
            pos += 4 + ext_len
            if ext_type != 0:
                continue
            list_len = int.from_bytes(ext[0:2], "big")
            if list_len + 2 != len(ext):
                return None
            i = 2
            while i < len(ext):
                name_type = ext[i]
                name_len = int.from_bytes(ext[i + 1:i + 3], "big")
                name = ext[i + 3:i + 3 + name_len]
                if len(name) != name_len:
                    return None
                if name_type == 0:
                    names.append(name.decode("ascii"))
                i += 3 + name_len
        if len(names) != 1:
            return None
        return names[0].rstrip(".").lower()
    except (IndexError, UnicodeDecodeError):
        return None


def _relay(client: socket.socket, upstream: socket.socket) -> None:
    """Copy bytes both ways until both sides close or nothing moves for _IDLE_SECONDS."""
    peers = (client, upstream)
    ended: set[socket.socket] = set()
    while len(ended) < 2:
        readable, _, _ = select.select([p for p in peers if p not in ended], [], [],
                                       _IDLE_SECONDS)
        if not readable:
            return
        for source in readable:
            destination = upstream if source is client else client
            try:
                data = source.recv(65536)
            except OSError:
                return
            if not data:
                ended.add(source)
                with contextlib.suppress(OSError):
                    destination.shutdown(socket.SHUT_WR)
                continue
            try:
                destination.sendall(data)
            except OSError:
                return


class ConnectAllowlistProxy:
    """CONNECT-only, exact-host, port-443-only tunnel proxy for one slot."""

    def __init__(
        self,
        *,
        bind_host: str,
        bind_port: int,
        allowed_sources: Sequence[str],
        allow_hosts: Sequence[str],
        max_connections: int = 32,
        resolver: Callable[[str], Sequence[str]] | None = None,
        connector: Callable[[str, int], socket.socket] | None = None,
        allow_private: bool = False,
        refuse_sources: Sequence[str] | None = None,
    ) -> None:
        self.bind_host = bind_host
        self.bind_port = bind_port
        self.allowed_sources = [ipaddress.ip_network(cidr) for cidr in allowed_sources]
        self.allow_hosts = frozenset(h.rstrip(".").lower() for h in allow_hosts)
        self._resolver = resolver or _resolve
        self._connector = connector or _connect
        self._allow_private = allow_private  # tests only: loopback upstreams
        # Host processes reach the gateway from the gateway address itself, which lies in the
        # slot subnet: refuse it, so only slot guests can tunnel (no slot token here).
        self._refuse_sources = frozenset(
            [bind_host] if refuse_sources is None else refuse_sources)
        self._sem = threading.BoundedSemaphore(max_connections)
        self._server: socketserver.ThreadingTCPServer | None = None
        self._thread: threading.Thread | None = None
        self._lock = threading.Lock()
        self._stats = {"tunnels": 0, "refused": 0}

    # --- lifecycle ---------------------------------------------------------

    def start(self) -> None:
        owner = self

        class Server(socketserver.ThreadingTCPServer):
            allow_reuse_address = True
            daemon_threads = True

        class Handler(socketserver.BaseRequestHandler):
            def handle(self) -> None:
                owner._handle(self.request, self.client_address)

        self._server = Server((self.bind_host, self.bind_port), Handler)
        self._thread = threading.Thread(
            target=self._server.serve_forever, kwargs={"poll_interval": 0.05},
            name="subagent-login-egress", daemon=True,
        )
        self._thread.start()

    def stop(self) -> None:
        server, thread = self._server, self._thread
        self._server = self._thread = None
        if server is not None:
            server.shutdown()
            server.server_close()
        if thread is not None:
            thread.join(timeout=3)

    @property
    def port(self) -> int:
        if self._server is None:
            raise RuntimeError("proxy is not running")
        return int(self._server.server_address[1])

    def stats(self) -> dict[str, int]:
        with self._lock:
            return dict(self._stats)

    # --- requests ----------------------------------------------------------

    def _bump(self, key: str) -> None:
        with self._lock:
            self._stats[key] += 1

    def _source_ok(self, peer: str) -> bool:
        try:
            addr = ipaddress.ip_address(peer.removeprefix("::ffff:"))
        except ValueError:
            return False
        if str(addr) in self._refuse_sources:
            return False
        return any(addr.version == net.version and addr in net for net in self.allowed_sources)

    def _refuse(self, client: socket.socket, status: bytes = b"403 Forbidden") -> None:
        self._bump("refused")
        with contextlib.suppress(OSError):
            client.sendall(b"HTTP/1.1 " + status + b"\r\nConnection: close\r\n"
                           b"Content-Length: 0\r\n\r\n")

    def _target(self, header: bytes) -> tuple[str, int] | None:
        line = header.split(b"\r\n", 1)[0].decode("latin-1")
        fields = line.split(" ")
        if len(fields) != 3 or fields[0] != "CONNECT" or not fields[2].startswith("HTTP/1."):
            return None
        host, sep, port_text = fields[1].rpartition(":")
        if not sep or not port_text.isdigit() or port_text != "443":
            return None
        host = host.rstrip(".").lower()
        if host not in self.allow_hosts:
            return None
        return host, 443

    def _public_address(self, host: str) -> str | None:
        try:
            candidates = list(self._resolver(host))
        except OSError:
            return None
        for candidate in candidates:
            try:
                ip = ipaddress.ip_address(candidate)
            except ValueError:
                continue
            if self._allow_private or (ip.is_global and not ip.is_multicast):
                return str(ip)
        return None

    def _handle(self, client: socket.socket, address: tuple) -> None:
        if not self._sem.acquire(blocking=False):
            self._refuse(client, b"503 Service Unavailable")
            return
        upstream: socket.socket | None = None
        try:
            if not self._source_ok(str(address[0])):
                self._refuse(client)
                return
            client.settimeout(15)
            data = b""
            while b"\r\n\r\n" not in data:
                chunk = client.recv(4096)
                if not chunk:
                    return
                data += chunk
                if len(data) > _MAX_HEADER:
                    self._refuse(client, b"431 Request Header Fields Too Large")
                    return
            end = data.index(b"\r\n\r\n") + 4
            header, early = data[:end], data[end:]
            target = self._target(header)
            if target is None:
                # The request line is worker-controlled and the worker holds a token: log no
                # part of it.
                _log.info("login egress refused a request that is not an allowed CONNECT")
                self._refuse(client)
                return
            host, port = target
            ip = self._public_address(host)
            if ip is None:
                _log.info("login egress refused %s: no public address", host)  # allowlisted
                self._refuse(client, b"502 Bad Gateway")
                return
            # Google fronts many hosts on the same addresses and routes by SNI: the
            # worker's ClientHello must name the host it asked for, or nothing is dialled.
            client.sendall(b"HTTP/1.1 200 Connection Established\r\n\r\n")
            hello = _read_client_hello(client, early)
            if hello is None or client_hello_sni(hello) != host:
                self._bump("refused")
                _log.info("login egress refused a tunnel to %s: TLS server name mismatch", host)
                return
            try:
                upstream = self._connector(ip, port)
            except OSError:
                self._bump("refused")
                return
            self._bump("tunnels")
            client.settimeout(None)
            upstream.settimeout(None)
            upstream.sendall(hello)
            _relay(client, upstream)
        except OSError:
            return
        finally:
            if upstream is not None:
                with contextlib.suppress(OSError):
                    upstream.close()
            self._sem.release()
