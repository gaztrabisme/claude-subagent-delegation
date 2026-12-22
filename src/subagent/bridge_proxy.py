"""Host-side HTTP reverse proxy for containerised workers (P1b BridgeProxy)."""
from __future__ import annotations

import contextlib
import errno
import hmac
import http.client
import http.server
import ipaddress
import json
import logging
import math
import posixpath
import re
import socket
import ssl
import threading
import time
from collections.abc import Callable, Collection, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import parse_qsl, unquote, urlsplit

from . import adapter as request_adapter

_log = logging.getLogger("subagent.bridge_proxy")

_STAT_KEYS = (
    "requests_total",
    "requests_forwarded",
    "requests_denied",
    "requests_rate_limited",
    "requests_oversized",
    "responses_cut",
    "request_bytes",
    "response_bytes",
    "tokens_used",
)

_TRAVERSAL_TOKENS = ("..", "%2e", "%2f", "%5c", "\\", "//")
_HOST_SKIP = {"content-length", "connection", "transfer-encoding", "keep-alive"}
_MAX_USAGE_TOKENS = 10**9
_MAX_JSON_INT = 1 << 64
_MAX_JSON_INT_CHARS = len(str(_MAX_JSON_INT)) + 1
_CAP_FIELDS = {"maxtokens", "maxcompletiontokens", "maxoutputtokens", "maxnewtokens"}
_MULTIPLIER_FIELDS = {"n", "candidatecount", "bestof"}
_GEN_CONFIG_KEY = "generationconfig"
_COUNT_TOKENS_PATH = "/v1/messages/count_tokens"
_READ_CHUNK_BYTES = 64 * 1024


def _has_unsupported_content_encoding(headers: Any) -> bool:
    for name, value in headers.items():
        if name.lower() != "content-encoding":
            continue
        for part in value.split(","):
            coding = part.strip().lower()
            if coding and coding != "identity":
                return True
    return False


def _no_duplicate_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    obj: dict[str, Any] = {}
    for key, value in pairs:
        if key in obj:
            raise ValueError(f"duplicate key: {key!r}")
        obj[key] = value
    return obj


def _reject_json_constant(token: str) -> Any:
    raise ValueError(f"invalid JSON constant: {token!r}")


def _parse_json_int(token: str) -> int:
    if len(token) > _MAX_JSON_INT_CHARS:
        raise ValueError("integer literal too large")
    val = int(token)
    if abs(val) > _MAX_JSON_INT:
        raise ValueError("integer literal out of range")
    return val


def _parse_json_float(token: str) -> float:
    val = float(token)
    if not math.isfinite(val):
        raise ValueError(f"non-finite float: {token!r}")
    return val


def _parse_json_body(body: bytes) -> tuple[dict[str, Any], bytes]:
    if body.startswith(b"\xef\xbb\xbf"):
        raise ValueError("UTF-8 BOM is not allowed")
    text = body.decode("utf-8")
    payload = json.loads(
        text,
        object_pairs_hook=_no_duplicate_keys,
        parse_constant=_reject_json_constant,
        parse_int=_parse_json_int,
        parse_float=_parse_json_float,
    )
    if not isinstance(payload, dict):
        raise ValueError("top-level JSON value must be an object")
    canonical = json.dumps(
        payload,
        separators=(",", ":"),
        ensure_ascii=False,
        allow_nan=False,
    ).encode("utf-8")
    return payload, canonical


def _has_forbidden_path_char(path: str) -> bool:
    return any(ch in "?#;" or ord(ch) < 0x20 or ord(ch) == 0x7F for ch in path)


def _valid_token_int(value: Any) -> int | None:
    if isinstance(value, int) and not isinstance(value, bool) and value >= 0:
        return value
    return None


def _norm_key(key: str) -> str:
    return key.lower().replace("_", "").replace("-", "")


def _scan_token_object(
    obj: dict[str, Any],
    caps: list[int],
    mult: int,
    *,
    allow_gen_config: bool = False,
) -> tuple[int, dict[str, Any] | None] | None:
    seen: set[str] = set()
    gen_cfg: dict[str, Any] | None = None
    for key, raw_val in obj.items():
        norm = _norm_key(key)
        if norm in seen:
            return None
        seen.add(norm)
        if norm in _CAP_FIELDS:
            val = _valid_token_int(raw_val)
            if val is None:
                return None
            caps.append(val)
        elif norm in _MULTIPLIER_FIELDS:
            val = _valid_token_int(raw_val)
            if val is None:
                return None
            mult = max(mult, val)
        elif allow_gen_config and norm == _GEN_CONFIG_KEY:
            if not isinstance(raw_val, dict):
                return None
            gen_cfg = raw_val
    return mult, gen_cfg


def _declared_tokens(
    payload: dict[str, Any] | None,
    route: Route,
    *,
    empty_is_zero: bool = False,
) -> int | None:
    if payload is None:
        if empty_is_zero:
            return 0
        return _valid_token_int(route.default_max_tokens)
    caps: list[int] = []
    scanned = _scan_token_object(payload, caps, 1, allow_gen_config=True)
    if scanned is None:
        return None
    mult, gen_cfg = scanned
    if gen_cfg is not None:
        nested = _scan_token_object(gen_cfg, caps, mult)
        if nested is None:
            return None
        mult, _ = nested
    if caps:
        base: int | None = max(caps)
    else:
        base = _valid_token_int(route.default_max_tokens)
        if base is None and empty_is_zero:
            base = 0
    if base is None:
        return None
    return base * mult


def _usage_tokens(usage: Any) -> int | None:
    if not isinstance(usage, dict):
        return None
    if "total_tokens" in usage:
        total = usage["total_tokens"]
        if (
            isinstance(total, int)
            and not isinstance(total, bool)
            and 0 <= total <= _MAX_USAGE_TOKENS
        ):
            return total
        return None
    has_in = "input_tokens" in usage or "prompt_tokens" in usage
    has_out = "output_tokens" in usage or "completion_tokens" in usage
    if not (has_in or has_out):
        return None
    inp = usage.get("input_tokens", usage.get("prompt_tokens", 0))
    out = usage.get("output_tokens", usage.get("completion_tokens", 0))
    if (
        isinstance(inp, int)
        and not isinstance(inp, bool)
        and isinstance(out, int)
        and not isinstance(out, bool)
        and inp >= 0
        and out >= 0
        and inp + out <= _MAX_USAGE_TOKENS
    ):
        return inp + out
    return None


def _extract_json_usage(raw_body: bytes) -> int | None:
    try:
        payload = json.loads(raw_body)
    except (ValueError, RecursionError):
        return None
    if isinstance(payload, list):
        last = None
        for item in payload:
            total = _meta_total(item)
            if total is not None:
                last = total
        return last
    if not isinstance(payload, dict):
        return None
    usage = _usage_tokens(payload.get("usage"))
    total = _meta_total(payload)
    if usage is None:
        return total
    return usage if total is None else usage + total


_API_KEY_HEADERS = ("x-goog-api-key", "x-api-key")


def _meta_total(payload: Any) -> int | None:
    meta = payload.get("usageMetadata") if isinstance(payload, dict) else None
    total = meta.get("totalTokenCount") if isinstance(meta, dict) else None
    if isinstance(total, int) and not isinstance(total, bool) and 0 <= total <= _MAX_USAGE_TOKENS:
        return total
    return None


def _gemini_total(raw_line: bytes) -> int | None:
    """Cumulative ``usageMetadata.totalTokenCount`` of one Gemini SSE data line."""
    text = raw_line.decode("utf-8", "ignore").strip()
    if not text.lower().startswith("data:"):
        return None
    try:
        payload = json.loads(text[len("data:"):].strip())
    except (ValueError, RecursionError):
        return None
    meta = payload.get("usageMetadata") if isinstance(payload, dict) else None
    total = meta.get("totalTokenCount") if isinstance(meta, dict) else None
    if isinstance(total, int) and not isinstance(total, bool) and 0 <= total <= _MAX_USAGE_TOKENS:
        return total
    return None


def _extract_sse_line_usage(raw_line: bytes) -> int | None:
    text = raw_line.decode("utf-8", "ignore").strip()
    if not text.lower().startswith("data:"):
        return None
    text = text[len("data:"):].strip()
    try:
        payload = json.loads(text)
    except (ValueError, RecursionError):
        return None
    if not isinstance(payload, dict):
        return None
    usage = payload.get("usage")
    if usage is None:
        for key in ("message", "response"):  # Anthropic message_start; Responses completed
            inner = payload.get(key)
            if isinstance(inner, dict) and inner.get("usage") is not None:
                usage = inner.get("usage")
                break
    return _usage_tokens(usage)


def _default_resolver(hostname: str) -> list[str]:
    return [info[4][0] for info in socket.getaddrinfo(hostname, None)]


def _normalize_peer(peer: str) -> str:
    if peer.lower().startswith("::ffff:"):
        return peer[len("::ffff:"):]
    return peer


def _source_allowed(proxy: BridgeProxy, peer: str) -> bool:
    try:
        src = ipaddress.ip_address(_normalize_peer(peer))
    except ValueError:
        return False
    for cidr in proxy.allowed_sources:
        try:
            net = ipaddress.ip_network(cidr)
        except ValueError:
            continue
        if src.version == net.version and src in net:
            return True
    return False


_HEADER_NAME_RE = re.compile(r"[A-Za-z0-9-]{1,64}")
_HEADER_VALUE_RE = re.compile(r"[\x21-\x7e](?:[\x20-\x7e]{0,16382}[\x21-\x7e])?")


def _checked_headers(headers: Mapping[str, str]) -> dict[str, str]:
    """A header provider's result: plain names and printable one-line values only."""
    out: dict[str, str] = {}
    for name, value in dict(headers).items():
        if not isinstance(name, str) or not _HEADER_NAME_RE.fullmatch(name):
            raise ValueError("bad header name")
        if not isinstance(value, str) or not _HEADER_VALUE_RE.fullmatch(value):
            raise ValueError("bad header value")
        out[name] = value
    if not out:
        raise ValueError("no headers")
    return out


def _bearer_matches(value: str | None, token: str) -> bool:
    """Whether ``Authorization: Bearer <token>`` carries exactly the slot token."""
    if value is None:
        return False
    scheme, separator, candidate = value.partition(" ")
    if not separator or scheme.lower() != "bearer" or not candidate:
        return False
    return hmac.compare_digest(candidate.encode(), token.encode())


@dataclass(frozen=True)
class Route:
    name: str
    upstream_base: str
    allow: list[tuple[str, str, Collection[str]]]
    inject_headers: dict[str, str]
    local: bool = False
    default_max_tokens: int | None = None
    adapter: str | None = None
    # Called once per request, in the proxy process, for headers whose values must not
    # live on the route object (a login token re-read from the owner's file). It may
    # raise: the request is then answered 502 and nothing is forwarded.
    header_provider: Callable[[], Mapping[str, str]] | None = field(
        default=None, compare=False, repr=False
    )


class _AdapterState:
    """One route's request adapter name and cached upstream model limits."""

    def __init__(self, name: str) -> None:
        self.name = name
        self.model_limits: dict[str, int | None] = {}
        self.negative_models: dict[str, float] = {}
        self.refresh_attempts: list[float] = []
        self.lock = threading.Lock()


def _check_verifying_context(ctx: Any) -> ssl.SSLContext:
    if not isinstance(ctx, ssl.SSLContext):
        raise TypeError("upstream_ssl_context must be an ssl.SSLContext")
    if ctx.verify_mode != ssl.CERT_REQUIRED or ctx.check_hostname is not True:
        raise ValueError(
            "upstream_ssl_context must verify certificates and hostnames"
        )
    return ctx


class _PinnedHTTPSConnection(http.client.HTTPSConnection):
    """TCP to a pinned IP; TLS SNI and verification use the route hostname."""

    def __init__(
        self,
        pinned_ip: str,
        port: int,
        server_hostname: str,
        context: ssl.SSLContext,
        timeout: float,
    ) -> None:
        super().__init__(pinned_ip, port, timeout=timeout, context=context)
        self._pinned_ip = pinned_ip
        self._server_hostname = server_hostname
        self._tls_context = context

    def connect(self) -> None:
        _check_verifying_context(self._tls_context)
        sock = socket.create_connection(
            (self._pinned_ip, self.port), self.timeout
        )
        try:
            sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            self.sock = self._tls_context.wrap_socket(
                sock, server_hostname=self._server_hostname
            )
        except BaseException:
            sock.close()
            raise


class _BridgeHTTPServer(http.server.ThreadingHTTPServer):
    request_queue_size = 128
    daemon_threads = True

    def process_request(self, request: Any, client_address: Any) -> None:
        proxy: BridgeProxy = self.proxy  # type: ignore[attr-defined]
        sem = proxy._conn_sem
        if sem is not None and not sem.acquire(blocking=False):
            try:
                with contextlib.suppress(OSError):
                    request.settimeout(0.5)
                    request.sendall(
                        b"HTTP/1.1 503 Service Unavailable\r\n"
                        b"Content-Length: 0\r\n"
                        b"Connection: close\r\n\r\n"
                    )
            finally:
                self.shutdown_request(request)
            return
        try:
            super().process_request(request, client_address)
        except Exception:
            if sem is not None:
                sem.release()
            raise

    def process_request_thread(self, request: Any, client_address: Any) -> None:
        proxy: BridgeProxy = self.proxy  # type: ignore[attr-defined]
        try:
            if proxy.client_timeout is not None:
                request.settimeout(proxy.client_timeout)
            self.finish_request(request, client_address)
        except OSError as exc:
            if exc.errno in (errno.ENOTCONN, errno.ECONNRESET):
                _log.warning(
                    "bridge client %s dropped the connection (%s)",
                    client_address[0] if client_address else "?",
                    errno.errorcode[exc.errno],
                )
            else:
                self.handle_error(request, client_address)
        except Exception:
            self.handle_error(request, client_address)
        finally:
            sem = proxy._conn_sem
            if sem is not None:
                sem.release()
            self.shutdown_request(request)


class BridgeProxy:
    """Host-side reverse proxy bound to a slot bridge."""

    def __init__(
        self,
        routes: Sequence[Route],
        *,
        bind_host: str = "127.0.0.1",
        bind_port: int = 0,
        slot_token: str,
        allowed_sources: Sequence[str],
        max_request_bytes: int,
        max_response_bytes: int,
        max_requests: int,
        max_tokens: int,
        bearer_auth: bool = False,
        api_key_header: str | None = None,
        default_route: str | None = None,
        resolver: Callable[[str], Sequence[str]] | None = None,
        upstream_opener: Callable[..., Any] | None = None,
        client_timeout: float | None = 30.0,
        max_connections: int | None = 64,
        upstream_ssl_context: ssl.SSLContext | None = None,
    ) -> None:
        if upstream_ssl_context is None:
            upstream_ssl_context = ssl.create_default_context()
        self.upstream_ssl_context = _check_verifying_context(upstream_ssl_context)
        self.routes = list(routes)
        self.bind_host = bind_host
        self.bind_port = bind_port
        self.slot_token = slot_token
        self.allowed_sources = list(allowed_sources)
        self.max_request_bytes = max_request_bytes
        self.max_response_bytes = max_response_bytes
        self.max_requests = max_requests
        self.max_tokens = max_tokens
        self.bearer_auth = bearer_auth
        if api_key_header is not None:
            if (
                not isinstance(api_key_header, str)
                or api_key_header.lower() not in _API_KEY_HEADERS
            ):
                raise ValueError(f"api_key_header must be one of {_API_KEY_HEADERS}")
            api_key_header = api_key_header.lower()
        self.api_key_header = api_key_header
        self.default_route = default_route
        self.resolver = resolver
        self.upstream_opener = upstream_opener
        self.client_timeout = client_timeout
        self.max_connections = max_connections
        self._conn_sem = (
            threading.BoundedSemaphore(max_connections)
            if max_connections is not None
            else None
        )
        self._counts = dict.fromkeys(_STAT_KEYS, 0)
        self._tokens_used = 0
        self._tokens_reserved = 0
        self._lock = threading.Lock()
        self._resolver = resolver or _default_resolver
        self._route_by_name = {route.name: route for route in self.routes}
        self._adapter_states: dict[str, _AdapterState] = {}
        for route in self.routes:
            name = getattr(route, "adapter", None)
            if not name:
                continue
            for adapter_name in (part.strip() for part in name.split(",")):
                if adapter_name not in request_adapter.ADAPTERS:
                    raise ValueError(
                        f"unknown adapter {adapter_name!r}; known: "
                        f"{', '.join(request_adapter.ADAPTERS)}")
            self._adapter_states[route.name] = _AdapterState(name)
        self._pinned_host: dict[str, str] = {}
        self._pinned_port: dict[str, int] = {}
        self._server: http.server.ThreadingHTTPServer | None = None
        self._thread: threading.Thread | None = None

    def _bump(self, key: str, n: int = 1) -> None:
        with self._lock:
            self._counts[key] += n

    def _adapter_connection(self, route: Route, timeout: float) -> Any:
        host = self._pinned_host[route.name]
        port = self._pinned_port[route.name]
        parts = urlsplit(route.upstream_base)
        if self.upstream_opener is not None:
            return self.upstream_opener(host, port)
        if parts.scheme == "https":
            return _PinnedHTTPSConnection(
                host, port, parts.hostname or host, self.upstream_ssl_context, timeout
            )
        return http.client.HTTPConnection(host, port, timeout=timeout)

    def _refresh_model_limits(self, route: Route, state: _AdapterState) -> None:
        """Read the upstream /v1/models map; a failure leaves the cache untouched."""
        parts = urlsplit(route.upstream_base)
        prefix = parts.path.rstrip("/")
        headers = dict(route.inject_headers)
        conn: Any = None
        try:
            conn = self._adapter_connection(route, 10)
            conn.request("GET", prefix + "/v1/models", headers=headers)
            resp = conn.getresponse()
            info = json.loads(resp.read()) if resp.status == 200 else None
            refreshed = request_adapter.parse_model_limits(info)
            if refreshed is not None:
                state.model_limits = refreshed
        except (OSError, http.client.HTTPException, ValueError):
            pass
        finally:
            if conn is not None:
                with contextlib.suppress(Exception):
                    conn.close()

    def _model_limit(
        self, route: Route, state: _AdapterState, model: Any
    ) -> int | None:
        limit = None
        if isinstance(model, str):
            # Cache hits never wait for discovery of a different model.
            if model in state.model_limits:
                limit = state.model_limits[model]
            elif not (state.negative_models.get(model, 0.0) > time.monotonic()):
                with state.lock:
                    now = time.monotonic()
                    if model in state.model_limits:
                        limit = state.model_limits[model]
                    elif not (state.negative_models.get(model, 0.0) > now) \
                            and request_adapter.allow_model_refresh(
                                state.refresh_attempts, now
                            ):
                        state.refresh_attempts.append(now)
                        self._refresh_model_limits(route, state)
                        limit = state.model_limits.get(model)
                        if limit is not None:
                            state.negative_models.pop(model, None)
                        else:
                            state.negative_models[model] = (
                                time.monotonic()
                                + request_adapter.MODEL_NEGATIVE_TTL_SECONDS
                            )
        if limit is None:
            _log.warning(
                "strip_sampling: model %r has no available max_model_len; request blocked",
                model if isinstance(model, str) else "<missing or invalid>",
            )
        return limit

    def _check_request_cap(self) -> bool:
        with self._lock:
            if self._counts["requests_forwarded"] >= self.max_requests:
                self._counts["requests_rate_limited"] += 1
                return False
            return True

    def _try_reserve(self, declared: int) -> bool:
        with self._lock:
            if (
                self._counts["requests_forwarded"] >= self.max_requests
                or self._tokens_used + self._tokens_reserved + declared > self.max_tokens
            ):
                self._counts["requests_rate_limited"] += 1
                return False
            self._counts["requests_forwarded"] += 1
            self._tokens_reserved += declared
            self._counts["tokens_used"] = self._tokens_used + self._tokens_reserved
            return True

    def _reconcile_tokens(self, reserved: int, actual: int | None) -> None:
        settled = reserved if actual is None else actual
        with self._lock:
            self._tokens_reserved -= reserved
            self._tokens_used += settled
            self._counts["tokens_used"] = self._tokens_used + self._tokens_reserved

    def start(self) -> None:
        self._pin_routes()
        server = _BridgeHTTPServer(
            (self.bind_host, self.bind_port), _BridgeHandler
        )
        server.proxy = self  # type: ignore[attr-defined]
        self._server = server
        self._thread = threading.Thread(target=server.serve_forever, daemon=True)
        self._thread.start()

    def _pin_routes(self) -> None:
        pinned_host: dict[str, str] = {}
        pinned_port: dict[str, int] = {}
        for route in self.routes:
            parts = urlsplit(route.upstream_base)
            host = parts.hostname
            if not host:
                raise ValueError(f"route {route.name!r}: upstream_base has no host")
            try:
                ip = ipaddress.ip_address(host)
            except ValueError:
                resolved = [a for a in (self._resolver(host) or []) if a]
                if not resolved:
                    raise ValueError(
                        f"route {route.name!r}: could not resolve {host!r}"
                    ) from None
                ip = ipaddress.ip_address(resolved[0])
            if (not ip.is_global or ip.is_multicast) and not route.local:
                raise ValueError(f"route {route.name!r}: non-global upstream {ip}")
            port = parts.port
            if port is None:
                port = 443 if parts.scheme == "https" else 80
            pinned_host[route.name] = str(ip)
            pinned_port[route.name] = port
        self._pinned_host = pinned_host
        self._pinned_port = pinned_port

    def stop(self) -> None:
        server, self._server = self._server, None
        if server is None:
            return
        server.shutdown()
        server.server_close()
        thread, self._thread = self._thread, None
        if thread is not None:
            thread.join(timeout=2)

    @property
    def port(self) -> int:
        if self._server is None:
            raise RuntimeError("bridge proxy not started")
        return int(self._server.server_address[1])

    def stats(self) -> dict[str, int]:
        with self._lock:
            return dict(self._counts)


class _BridgeHandler(http.server.BaseHTTPRequestHandler):
    def log_message(self, *args: object) -> None:
        return

    def do_GET(self) -> None:
        self._handle()

    def do_POST(self) -> None:
        self._handle()

    def do_DELETE(self) -> None:
        self._handle()

    def do_CONNECT(self) -> None:
        self._handle()

    def __getattr__(self, name: str) -> Any:
        if name.startswith("do_"):
            return lambda: self._handle()
        raise AttributeError(name)

    def _handle(self) -> None:
        proxy = self.server.proxy
        proxy._bump("requests_total")
        self._dynamic_headers: dict[str, str] = {}

        tokens = self.headers.get_all("X-Slot-Token") or []
        auths = self.headers.get_all("Authorization") or []
        if len(tokens) > 1 or (proxy.bearer_auth and len(auths) > 1):
            self._deny(proxy, 403)
            return
        token = tokens[0] if tokens else None
        if token is not None:
            if not hmac.compare_digest(
                str(token).encode(), proxy.slot_token.encode()
            ):
                self._deny(proxy, 403)
                return
        elif self.headers.get("Authorization") is not None and proxy.bearer_auth:
            if not _bearer_matches(self.headers.get("Authorization"), proxy.slot_token):
                self._deny(proxy, 403)
                return
        elif proxy.api_key_header is not None:
            values = self.headers.get_all(proxy.api_key_header) or []
            if len(values) != 1 or not hmac.compare_digest(
                str(values[0]).encode(), proxy.slot_token.encode()
            ):
                self._deny(proxy, 403)
                return
        else:
            self._deny(proxy, 403)
            return

        if not _source_allowed(proxy, self.client_address[0]):
            self._deny(proxy, 403)
            return

        if self.command.upper() == "CONNECT":
            self._deny(proxy, 403)
            return

        parts = urlsplit(self.path)
        raw_path = parts.path
        if parts.fragment or any(t in raw_path.lower() for t in _TRAVERSAL_TOKENS):
            self._deny(proxy, 403)
            return
        decoded_path = unquote(raw_path)
        if (
            "\\" in decoded_path
            or "//" in decoded_path
            or posixpath.normpath(decoded_path) != decoded_path
        ):
            self._deny(proxy, 403)
            return

        segments = decoded_path.split("/", 2)
        route = (
            proxy._route_by_name.get(segments[1])
            if len(segments) >= 2 and segments[1]
            else None
        )
        if route is not None:
            rel_path = "/" + segments[2] if len(segments) == 3 else "/"
        elif proxy.default_route is not None:
            route = proxy._route_by_name.get(proxy.default_route)
            if route is None:
                self._deny(proxy, 404)
                return
            # The first segment is not a route name: the whole path is the
            # upstream-relative path, so the forwarded path is unchanged.
            rel_path = decoded_path
        else:
            self._deny(proxy, 404)
            return

        if ";" in parts.query:
            self._deny(proxy, 403)
            return
        query_keys = {key for key, _ in parse_qsl(parts.query, keep_blank_values=True)}
        if not self._allowed(route, self.command, rel_path, query_keys):
            self._deny(proxy, 403)
            return

        if "%" in decoded_path or _has_forbidden_path_char(decoded_path):
            self._deny(proxy, 403)
            return

        adapter_state = proxy._adapter_states.get(route.name)
        if adapter_state is not None and not request_adapter.adapts_path(
            adapter_state.name, rel_path
        ):
            self._deny(proxy, 403)
            return

        if _has_unsupported_content_encoding(self.headers):
            self._deny(proxy, 415)
            return

        length = self._content_length()
        if length > proxy.max_request_bytes:
            self._oversized(proxy)
            return
        body = self.rfile.read(length) if length > 0 else b""
        if len(body) > proxy.max_request_bytes:
            self._oversized(proxy)
            return

        if body:
            try:
                payload, forward_body = _parse_json_body(body)
            except (ValueError, RecursionError):
                self._deny(proxy, 400)
                return
        else:
            payload, forward_body = None, b""

        if adapter_state is not None and body:
            try:
                limit = None
                if request_adapter.needs_model_limit(adapter_state.name, rel_path):
                    model = payload.get("model") if isinstance(payload, dict) else None
                    limit = proxy._model_limit(route, adapter_state, model)
                    if limit is None:
                        self._send_502()
                        return
                adapted = request_adapter.adapt_body(
                    adapter_state.name, rel_path, forward_body, limit
                )
            except Exception:  # noqa: BLE001
                if request_adapter.blocks_on_error(adapter_state.name, rel_path):
                    _log.warning(
                        "adapter %s failed; request blocked",
                        adapter_state.name, exc_info=True,
                    )
                    self._send_502()
                    return
                _log.warning(
                    "adapter %s failed; forwarding the body as sent",
                    adapter_state.name, exc_info=True,
                )
                adapted = forward_body
            if adapted != forward_body:
                forward_body = adapted
                try:
                    adapted_payload = json.loads(adapted)
                except (ValueError, RecursionError):
                    adapted_payload = None
                if isinstance(adapted_payload, dict):
                    payload = adapted_payload

        declared = _declared_tokens(
            payload, route, empty_is_zero=rel_path == _COUNT_TOKENS_PATH
        )
        if declared is None:
            self._deny(proxy, 400)
            return

        if route.header_provider is not None:
            try:
                dynamic = _checked_headers(route.header_provider())
            except Exception as exc:  # noqa: BLE001 - never forward without the headers
                # The type name only: a message could quote what was read.
                _log.warning("route %s: header provider failed (%s)",
                             route.name, type(exc).__name__)
                self._send_502()
                return
            self._dynamic_headers = dynamic

        if not proxy._try_reserve(declared):
            self.close_connection = True
            self.send_error(429)
            return

        self._forward(
            proxy, route, rel_path, parts.query, forward_body, reserved=declared
        )

    def _deny(self, proxy: BridgeProxy, status: int) -> None:
        proxy._bump("requests_denied")
        self.close_connection = True
        self.send_error(status)

    def _oversized(self, proxy: BridgeProxy) -> None:
        proxy._bump("requests_oversized")
        self.close_connection = True
        self.send_error(413)

    def _allowed(
        self,
        route: Route,
        command: str,
        rel_path: str,
        query_keys: set[str],
    ) -> bool:
        method = command.upper()
        # The query string is matched separately against the allowed keys;
        # it is never part of the path pattern.
        match_path = rel_path.split("?", 1)[0]
        for match_method, path_regex, allowed_query_keys in route.allow:
            if match_method.upper() != method:
                continue
            try:
                path_match = re.fullmatch(path_regex, match_path)
            except re.error:
                continue
            if path_match and query_keys.issubset(set(allowed_query_keys)):
                return True
        return False

    def _content_length(self) -> int:
        try:
            return max(0, int(self.headers.get("Content-Length") or 0))
        except ValueError:
            return 0

    def _filtered_request_headers(self, route: Route, authority: str) -> dict[str, str]:
        inject = {**route.inject_headers, **getattr(self, "_dynamic_headers", {})}
        strip = {
            "host",
            "content-length",
            "connection",
            "keep-alive",
            "proxy-authenticate",
            "proxy-authorization",
            "te",
            "trailer",
            "transfer-encoding",
            "upgrade",
            "accept-encoding",
            "x-slot-token",
            "authorization",
            "x-api-key",
            "x-goog-api-key",
            "cookie",
        }
        strip.update(key.lower() for key in inject)
        connection = self.headers.get("Connection")
        if connection:
            strip.update(
                name.strip().lower() for name in connection.split(",") if name.strip()
            )
        headers: dict[str, str] = {}
        for name, value in self.headers.items():
            if name.lower() in strip:
                continue
            headers[name] = value
        for name, value in inject.items():
            headers[name] = value
        headers["Accept-Encoding"] = "identity"
        headers["Host"] = authority
        return headers

    def _send_502(self) -> None:
        payload = b"Bad Gateway\n"
        self.close_connection = True
        self.send_response(502, "Bad Gateway")
        self.send_header("Content-Type", "text/plain; charset=utf-8")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        if self.command.upper() != "HEAD":
            self.wfile.write(payload)

    def _forward(
        self,
        proxy: BridgeProxy,
        route: Route,
        rel_path: str,
        query: str,
        body: bytes,
        *,
        reserved: int = 0,
    ) -> None:
        host = proxy._pinned_host[route.name]
        port = proxy._pinned_port[route.name]
        parts = urlsplit(route.upstream_base)
        base_prefix = parts.path.rstrip("/")
        path = base_prefix + rel_path + ("?" + query if query else "")

        conn: Any = None
        headers_sent = False
        reconciled = False

        def _settle(actual: int | None) -> None:
            nonlocal reconciled
            if not reconciled:
                reconciled = True
                proxy._reconcile_tokens(reserved, actual)

        try:
            if proxy.upstream_opener is not None:
                conn = proxy.upstream_opener(host, port)
            elif parts.scheme == "https":
                conn = _PinnedHTTPSConnection(
                    host,
                    port,
                    parts.hostname or host,
                    proxy.upstream_ssl_context,
                    30,
                )
            else:
                conn = http.client.HTTPConnection(host, port, timeout=30)
            headers = self._filtered_request_headers(route, parts.netloc)
            if body:
                headers["Content-Length"] = str(len(body))
            conn.request(self.command, path, body=body, headers=headers)
            response = conn.getresponse()
            resp_headers = list(response.headers.items())
            status = response.status
            encodings = [
                part.strip().lower()
                for name, value in resp_headers
                if name.lower() == "content-encoding"
                for part in value.split(",")
                if part.strip()
            ]
            if any(enc != "identity" for enc in encodings):
                with proxy._lock:
                    proxy._counts["request_bytes"] += len(body)
                _settle(None)
                self._send_502()
                return
            streaming = self._is_sse(response)
            if streaming:
                with proxy._lock:
                    proxy._counts["request_bytes"] += len(body)
                headers_sent = True
                actual_sse = self._stream_sse(proxy, response, resp_headers, status)
                _settle(actual_sse)
                return
            chunks = bytearray()
            limit = proxy.max_response_bytes
            while True:
                remaining = limit - len(chunks) + 1
                chunk = response.read(min(_READ_CHUNK_BYTES, remaining))
                if not chunk:
                    break
                chunks.extend(chunk)
                if len(chunks) > limit:
                    break
            resp_body_raw = bytes(chunks)
        except Exception:
            _settle(None)
            if not headers_sent:
                with contextlib.suppress(OSError):
                    self._send_502()
            else:
                self.close_connection = True
            return
        finally:
            if conn is not None:
                with contextlib.suppress(Exception):
                    conn.close()

        with proxy._lock:
            proxy._counts["request_bytes"] += len(body)

        if len(resp_body_raw) > proxy.max_response_bytes:
            _settle(None)
            proxy._bump("responses_cut")
            self.close_connection = True
            self.send_error(502)
            return

        resp_body = self._redact_bytes(resp_body_raw, proxy)
        _settle(_extract_json_usage(resp_body_raw))
        with proxy._lock:
            proxy._counts["response_bytes"] += len(resp_body)
        headers_out = [
            (
                self._redact_text(name, proxy),
                self._redact_text(value, proxy),
            )
            for name, value in resp_headers
            if name.lower() not in _HOST_SKIP
        ]

        self.send_response(status)
        for name, value in headers_out:
            self.send_header(name, value)
        self.send_header("Content-Length", str(len(resp_body)))
        self.end_headers()
        if self.command.upper() != "HEAD":
            self.wfile.write(resp_body)

    def _is_sse(self, response: http.client.HTTPResponse) -> bool:
        content_type = response.headers.get("Content-Type", "") or ""
        return content_type.strip().lower().startswith("text/event-stream")

    def _carry_split(self, buf: bytes, carry_len: int) -> int:
        if carry_len <= 0 or not buf:
            return len(buf)
        non_nl = 0
        idx = len(buf)
        max_keep = carry_len * 3
        while idx > 0 and non_nl < carry_len and (len(buf) - idx) < max_keep:
            idx -= 1
            if buf[idx] not in (10, 13):
                non_nl += 1
        return idx

    def _stream_sse(
        self,
        proxy: BridgeProxy,
        response: http.client.HTTPResponse,
        resp_headers: list[tuple[str, str]],
        status: int,
    ) -> int | None:
        headers_out = [
            (self._redact_text(name, proxy), self._redact_text(value, proxy))
            for name, value in resp_headers
            if name.lower() not in _HOST_SKIP
        ]
        self.send_response(status)
        for name, value in headers_out:
            self.send_header(name, value)
        self.end_headers()

        secrets = self._secret_values(proxy)
        max_secret = max((len(s.encode("utf-8", "ignore")) for s in secrets), default=0)
        carry_len = max(0, max_secret - 1)
        buf = b""
        sent = 0
        sse_usage: int | None = None
        gemini_last: int | None = None
        while True:
            remaining = proxy.max_response_bytes - sent + 1
            read_limit = min(_READ_CHUNK_BYTES, max(1, remaining))
            line = response.readline(read_limit)
            if not line:
                break
            line_tokens = _extract_sse_line_usage(line)
            if line_tokens is not None:
                sse_usage = (sse_usage or 0) + line_tokens
            g_total = _gemini_total(line)
            if g_total is not None:
                gemini_last = g_total
            is_event_end = line in (b"\n", b"\r\n") and (
                not buf or buf.endswith(b"\n")
            )
            buf = self._redact_bytes(buf + line, proxy)
            split_at = len(buf) if is_event_end else self._carry_split(buf, carry_len)
            to_write, buf = buf[:split_at], buf[split_at:]
            if to_write:
                budget = proxy.max_response_bytes - sent
                if budget <= 0 or len(to_write) > budget:
                    if budget > 0:
                        self.wfile.write(to_write[:budget])
                        self.wfile.flush()
                        sent += budget
                    proxy._bump("responses_cut")
                    self.close_connection = True
                    self._count_streamed_bytes(proxy, sent)
                    return None
                self.wfile.write(to_write)
                self.wfile.flush()
                sent += len(to_write)
            if sent >= proxy.max_response_bytes and buf:
                proxy._bump("responses_cut")
                self.close_connection = True
                self._count_streamed_bytes(proxy, sent)
                return None
        if buf:
            buf = self._redact_bytes(buf, proxy)
            budget = proxy.max_response_bytes - sent
            if len(buf) > budget:
                if budget > 0:
                    self.wfile.write(buf[:budget])
                    self.wfile.flush()
                    sent += budget
                proxy._bump("responses_cut")
                self.close_connection = True
                self._count_streamed_bytes(proxy, sent)
                return None
            self.wfile.write(buf)
            self.wfile.flush()
            sent += len(buf)
        # Stream completed; count whatever was forwarded.
        self._count_streamed_bytes(proxy, sent)
        if gemini_last is not None:
            return (sse_usage or 0) + gemini_last
        return sse_usage

    def _count_streamed_bytes(self, proxy: BridgeProxy, amount: int) -> None:
        if amount <= 0:
            return
        with proxy._lock:
            proxy._counts["response_bytes"] += amount

    def _secret_values(self, proxy: BridgeProxy) -> list[str]:
        values: list[str] = []
        seen: set[str] = set()

        def _add(val: str) -> None:
            if val and val not in seen:
                seen.add(val)
                values.append(val)

        injected = [v for route in proxy.routes for v in route.inject_headers.values()]
        injected.extend(getattr(self, "_dynamic_headers", {}).values())
        for secret in injected:
            _add(secret)
            parts = secret.strip().split(None, 1)
            if len(parts) == 2:
                _add(parts[1].strip())
        _add(proxy.slot_token)
        return sorted(values, key=len, reverse=True)

    def _redact_bytes(self, data: bytes, proxy: BridgeProxy) -> bytes:
        for secret in self._secret_values(proxy):
            raw = secret.encode("utf-8", "ignore")
            if not raw:
                continue
            data = data.replace(raw, b"[REDACTED]")
            if b"\n" in data or b"\r" in data:
                pat = b"[\r\n]*".join(re.escape(bytes([b])) for b in raw)
                data = re.sub(pat, b"[REDACTED]", data)
        return data

    def _redact_text(self, value: str, proxy: BridgeProxy) -> str:
        for secret in self._secret_values(proxy):
            value = value.replace(secret, "[REDACTED]")
        return value
