"""Fixtures for BRIDGE-TLS: a throwaway CA, leaf certificates and loopback TLS upstreams.

Everything runs on 127.0.0.1. Certificates are generated at test time with the
``cryptography`` package (a dependency of the project's dev environment); nothing is
read from or written outside pytest's tmp directories.
"""
from __future__ import annotations

import contextlib
import datetime as dt
import http.client
import http.server
import ipaddress
import json
import socket
import ssl
import threading
import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pytest

x509 = pytest.importorskip("cryptography.x509")
from cryptography.hazmat.primitives import hashes, serialization  # noqa: E402
from cryptography.hazmat.primitives.asymmetric import ec  # noqa: E402
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID  # noqa: E402

from subagent.bridge_proxy import BridgeProxy, Route  # noqa: E402

HOSTNAME = "upstream.test"
OTHER_HOSTNAME = "other.test"
SLOT_TOKEN = "slot-token-bridge-tls-0123456789"
API_SECRET = "sk-bridge-tls-SECRET-do-not-leak-5f3a9c"
DECLARED = 50


# --------------------------------------------------------------------------- PKI


@dataclass
class CertPair:
    cert: Path
    key: Path


@dataclass
class PKI:
    ca_cert: Path
    good: CertPair  # signed by the CA, SAN DNS:upstream.test
    wrong_name: CertPair  # signed by the CA, SAN DNS:other.test only
    ip_only: CertPair  # signed by the CA, SAN IP:127.0.0.1 only
    self_signed: CertPair  # SAN DNS:upstream.test, not signed by the CA
    expired: CertPair  # signed by the CA, SAN DNS:upstream.test, notAfter in the past


def _key() -> ec.EllipticCurvePrivateKey:
    return ec.generate_private_key(ec.SECP256R1())


def _write(dirpath: Path, name: str, cert: Any, key: Any) -> CertPair:
    cert_path = dirpath / f"{name}.crt"
    key_path = dirpath / f"{name}.key"
    cert_path.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    key_path.write_bytes(
        key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
    )
    return CertPair(cert_path, key_path)


def _leaf(
    *,
    common_name: str,
    sans: list[Any],
    issuer_cert: Any | None,
    issuer_key: Any | None,
    not_before: dt.datetime,
    not_after: dt.datetime,
) -> tuple[Any, Any]:
    key = _key()
    subject = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, common_name)])
    issuer = issuer_cert.subject if issuer_cert is not None else subject
    signer = issuer_key if issuer_key is not None else key
    builder = (
        x509.CertificateBuilder()
        .subject_name(subject)
        .issuer_name(issuer)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(not_before)
        .not_valid_after(not_after)
        .add_extension(x509.SubjectAlternativeName(sans), critical=False)
        .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
        .add_extension(
            x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]), critical=False
        )
        .add_extension(
            x509.SubjectKeyIdentifier.from_public_key(key.public_key()), critical=False
        )
    )
    if issuer_cert is not None:
        builder = builder.add_extension(
            x509.AuthorityKeyIdentifier.from_issuer_public_key(issuer_key.public_key()),
            critical=False,
        )
    cert = builder.sign(signer, hashes.SHA256())
    return cert, key


@pytest.fixture(scope="session")
def pki(tmp_path_factory: pytest.TempPathFactory) -> PKI:
    d = tmp_path_factory.mktemp("bridge_tls_pki")
    now = dt.datetime.now(dt.UTC)
    start = now - dt.timedelta(days=1)
    end = now + dt.timedelta(days=30)

    ca_key = _key()
    ca_name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "bridge-tls test CA")])
    ca_cert = (
        x509.CertificateBuilder()
        .subject_name(ca_name)
        .issuer_name(ca_name)
        .public_key(ca_key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(start)
        .not_valid_after(end)
        .add_extension(x509.BasicConstraints(ca=True, path_length=0), critical=True)
        .add_extension(
            x509.KeyUsage(
                digital_signature=True,
                content_commitment=False,
                key_encipherment=False,
                data_encipherment=False,
                key_agreement=False,
                key_cert_sign=True,
                crl_sign=True,
                encipher_only=False,
                decipher_only=False,
            ),
            critical=True,
        )
        .add_extension(
            x509.SubjectKeyIdentifier.from_public_key(ca_key.public_key()), critical=False
        )
        .sign(ca_key, hashes.SHA256())
    )
    ca_path = _write(d, "ca", ca_cert, ca_key).cert

    def signed(name: str, cn: str, sans: list[Any], **kw: Any) -> CertPair:
        kw.setdefault("not_before", start)
        kw.setdefault("not_after", end)
        cert, key = _leaf(
            common_name=cn, sans=sans, issuer_cert=ca_cert, issuer_key=ca_key, **kw
        )
        return _write(d, name, cert, key)

    good = signed("good", HOSTNAME, [x509.DNSName(HOSTNAME)])
    wrong = signed("wrong", OTHER_HOSTNAME, [x509.DNSName(OTHER_HOSTNAME)])
    ip_only = signed(
        "ip_only", "127.0.0.1", [x509.IPAddress(ipaddress.ip_address("127.0.0.1"))]
    )
    expired = signed(
        "expired",
        HOSTNAME,
        [x509.DNSName(HOSTNAME)],
        not_before=now - dt.timedelta(days=60),
        not_after=now - dt.timedelta(days=30),
    )
    ss_cert, ss_key = _leaf(
        common_name=HOSTNAME,
        sans=[x509.DNSName(HOSTNAME)],
        issuer_cert=None,
        issuer_key=None,
        not_before=start,
        not_after=end,
    )
    self_signed = _write(d, "self_signed", ss_cert, ss_key)
    return PKI(ca_path, good, wrong, ip_only, self_signed, expired)


@pytest.fixture
def trust_ctx(pki: PKI) -> ssl.SSLContext:
    """A client context that trusts only the test CA, verification fully on."""
    ctx = ssl.create_default_context(cafile=str(pki.ca_cert))
    assert ctx.verify_mode == ssl.CERT_REQUIRED and ctx.check_hostname
    return ctx


# --------------------------------------------------------------------------- upstreams

Responder = Callable[[http.server.BaseHTTPRequestHandler, bytes], None]


def json_responder(handler: http.server.BaseHTTPRequestHandler, body: bytes) -> None:
    payload = json.dumps(
        {"id": "msg_1", "content": [{"type": "text", "text": "hello over tls"}],
         "usage": {"input_tokens": 3, "output_tokens": 4}}
    ).encode()
    handler.send_response(200)
    handler.send_header("Content-Type", "application/json")
    handler.send_header("Content-Length", str(len(payload)))
    handler.end_headers()
    handler.wfile.write(payload)


SSE_BODY = (
    b"event: message_start\n"
    b'data: {"type":"message_start","message":{"usage":{"input_tokens":2,"output_tokens":0}}}\n'
    b"\n"
    b"event: content_block_delta\n"
    b'data: {"type":"content_block_delta","delta":{"type":"text_delta","text":"hi"}}\n'
    b"\n"
    b"event: message_delta\n"
    b'data: {"type":"message_delta","usage":{"output_tokens":5}}\n'
    b"\n"
)


def sse_responder(handler: http.server.BaseHTTPRequestHandler, body: bytes) -> None:
    handler.send_response(200)
    handler.send_header("Content-Type", "text/event-stream")
    handler.send_header("Connection", "close")
    handler.end_headers()
    for event in SSE_BODY.split(b"\n\n"):
        if event:
            handler.wfile.write(event + b"\n\n")
            handler.wfile.flush()
            time.sleep(0.01)
    handler.close_connection = True


@dataclass
class UpstreamState:
    responder: Responder = json_responder
    requests: list[dict[str, Any]] = field(default_factory=list)
    sni: list[str | None] = field(default_factory=list)
    tcp_connections: int = 0
    handshakes_ok: int = 0
    handshake_failures: list[str] = field(default_factory=list)
    lock: threading.Lock = field(default_factory=threading.Lock)

    def settled(self) -> bool:
        with self.lock:
            return self.tcp_connections == self.handshakes_ok + len(self.handshake_failures)


class _RecordingHandler(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *args: object) -> None:
        return

    def _any(self) -> None:
        state: UpstreamState = self.server.state  # type: ignore[attr-defined]
        length = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(length) if length else b""
        with state.lock:
            state.requests.append(
                {
                    "method": self.command,
                    "path": self.path,
                    "headers": list(self.headers.items()),
                    "body": body,
                }
            )
        state.responder(self, body)

    do_GET = _any
    do_POST = _any


class _TLSUpstream(http.server.ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, ctx: ssl.SSLContext | None, state: UpstreamState) -> None:
        super().__init__(("127.0.0.1", 0), _RecordingHandler)
        self.ctx = ctx
        self.state = state

    def get_request(self) -> tuple[Any, Any]:
        sock, addr = super().get_request()
        with self.state.lock:
            self.state.tcp_connections += 1
        if self.ctx is None:
            return sock, addr
        return self.ctx.wrap_socket(sock, server_side=True, do_handshake_on_connect=False), addr

    def finish_request(self, request: Any, client_address: Any) -> None:
        if self.ctx is not None:
            request.settimeout(5)
            try:
                request.do_handshake()
            except (ssl.SSLError, OSError) as exc:
                with self.state.lock:
                    self.state.handshake_failures.append(repr(exc))
                return
        with self.state.lock:
            self.state.handshakes_ok += 1
        super().finish_request(request, client_address)

    def handle_error(self, request: Any, client_address: Any) -> None:
        return


@dataclass
class Upstream:
    server: _TLSUpstream
    state: UpstreamState

    @property
    def port(self) -> int:
        return int(self.server.server_address[1])

    def wait_settled(self, timeout: float = 5.0) -> None:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if self.state.settled():
                return
            time.sleep(0.02)


def _server_ctx(pair: CertPair, state: UpstreamState) -> ssl.SSLContext:
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.load_cert_chain(str(pair.cert), str(pair.key))

    def _sni(sslobj: Any, server_name: str | None, _ctx: Any) -> None:
        with state.lock:
            state.sni.append(server_name)

    ctx.sni_callback = _sni
    return ctx


@contextlib.contextmanager
def _serve(pair: CertPair | None) -> Iterator[Upstream]:
    state = UpstreamState()
    ctx = _server_ctx(pair, state) if pair is not None else None
    server = _TLSUpstream(ctx, state)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield Upstream(server, state)
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


@pytest.fixture
def tls_upstream_factory(pki: PKI) -> Iterator[Callable[[str], Upstream]]:
    """Start a TLS upstream on 127.0.0.1 with the named certificate of ``pki``."""
    stack = contextlib.ExitStack()

    def make(which: str) -> Upstream:
        return stack.enter_context(_serve(getattr(pki, which)))

    with stack:
        yield make


@pytest.fixture
def good_upstream(tls_upstream_factory: Callable[[str], Upstream]) -> Upstream:
    return tls_upstream_factory("good")


@pytest.fixture
def plain_upstream() -> Iterator[Upstream]:
    with _serve(None) as up:
        yield up


# --------------------------------------------------------------------------- proxy helpers


class Resolver:
    """Maps names to addresses and records every call; can be told to fail after start."""

    def __init__(self, mapping: dict[str, str]) -> None:
        self.mapping = dict(mapping)
        self.calls: list[str] = []
        self.fail = False

    def __call__(self, hostname: str) -> list[str]:
        self.calls.append(hostname)
        if self.fail:
            raise RuntimeError(f"resolver called after start for {hostname!r}")
        return [self.mapping[hostname]]


def make_route(base: str, *, inject: dict[str, str] | None = None) -> Route:
    return Route(
        name="llm",
        upstream_base=base,
        allow=[("POST", r"/v1/messages", set())],
        inject_headers={"x-api-key": API_SECRET} if inject is None else inject,
        local=True,
    )


def make_proxy(route: Route, resolver: Resolver | None = None, **kwargs: Any) -> BridgeProxy:
    return BridgeProxy(
        [route],
        bind_host="127.0.0.1",
        bind_port=0,
        slot_token=SLOT_TOKEN,
        allowed_sources=["127.0.0.1/32"],
        max_request_bytes=1 << 20,
        max_response_bytes=1 << 20,
        max_requests=100,
        max_tokens=100_000,
        resolver=resolver,
        **kwargs,
    )


@contextlib.contextmanager
def running(proxy: BridgeProxy) -> Iterator[BridgeProxy]:
    proxy.start()
    try:
        yield proxy
    finally:
        proxy.stop()


def post(proxy: BridgeProxy, body: bytes | None = None) -> tuple[int, dict[str, str], bytes]:
    if body is None:
        body = json.dumps({"model": "m", "max_tokens": DECLARED, "messages": []}).encode()
    conn = http.client.HTTPConnection("127.0.0.1", proxy.port, timeout=15)
    try:
        conn.request(
            "POST",
            "/llm/v1/messages",
            body=body,
            headers={"X-Slot-Token": SLOT_TOKEN, "Content-Type": "application/json"},
        )
        resp = conn.getresponse()
        return resp.status, {k.lower(): v for k, v in resp.headers.items()}, resp.read()
    finally:
        conn.close()


def header(req: dict[str, Any], name: str) -> list[str]:
    return [v for k, v in req["headers"] if k.lower() == name.lower()]


@pytest.fixture
def no_hostname_dns(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Fail and record any getaddrinfo call for the made-up upstream names."""
    seen: list[str] = []
    real = socket.getaddrinfo

    def guarded(host: Any, *args: Any, **kwargs: Any) -> Any:
        name = host.decode() if isinstance(host, bytes) else host
        if isinstance(name, str) and name.lower().rstrip(".") in {
            HOSTNAME, OTHER_HOSTNAME, "plain.test"
        }:
            seen.append(name)
            raise socket.gaierror(socket.EAI_NONAME, "blocked by test: name must not be resolved")
        return real(host, *args, **kwargs)

    monkeypatch.setattr(socket, "getaddrinfo", guarded)
    return seen
