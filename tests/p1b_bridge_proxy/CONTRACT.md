# BridgeProxy Acceptance Contract (`subagent.bridge_proxy`)

Module to implement: `src/subagent/bridge_proxy.py`

## Purpose

Host-side HTTP reverse proxy bound to a slot bridge (`<bind_host>:<bind_port>`). A containerised worker sends plain HTTP requests to `http://<bind>/<route-name>/<path>` with header `X-Slot-Token`. The proxy authenticates the caller, enforces route/method/path/query allowlists, strips worker credentials, injects the real upstream API headers, enforces byte/request/token caps, redacts secrets on exit, and pins DNS resolution at startup.

## Public API

### `Route` (dataclass)

```python
@dataclass(frozen=True)
class Route:
    name: str
    upstream_base: str
    allow: list[tuple[str, str, Collection[str]]]
    inject_headers: dict[str, str]
    local: bool = False
```

- `name`: non-empty single path segment identifying the route (`/name/...`). Must not contain `/` or `..`.
- `upstream_base`: HTTP or HTTPS base URL of the upstream server (e.g. `"http://127.0.0.1:9000"` or `"https://api.example.com/base"`).
- `allow`: list of `(method, path_regex, allowed_query_keys)` tuples:
  - `method`: HTTP method string (matched case-insensitively, e.g. `"POST"`).
  - `path_regex`: Python regex matched with `re.fullmatch` against the normalized route-relative path (starting with `"/"`, e.g. `r"/v1/messages"`).
  - `allowed_query_keys`: collection (`set`, `list`, `tuple`, `frozenset`) of allowed query parameter names. Empty query strings are always permitted; any query key not in `allowed_query_keys` is rejected.
- `inject_headers`: mapping of header names to secret values injected on upstream requests.
- `local`: when `False` (default), `start()` refuses upstream hosts that are or resolve to non-global IPs (loopback, RFC1918 private, link-local, CGNAT, reserved, multicast, unspecified). When `True`, local/private/loopback upstream IPs are allowed.

### `BridgeProxy`

```python
class BridgeProxy:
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
        resolver: Callable[[str], Sequence[str]] | None = None,
        upstream_opener: Callable[..., Any] | None = None,
    ) -> None: ...

    def start(self) -> None: ...
    def stop(self) -> None: ...

    @property
    def port(self) -> int: ...

    def stats(self) -> dict[str, int]: ...
```

- `allowed_sources`: list of CIDR strings (e.g. `["127.0.0.1/32"]`). Empty list denies all callers.
- `resolver`: optional callable `(hostname: str) -> Sequence[str]` returning resolved IP strings. Defaults to `socket.getaddrinfo`.
- `upstream_opener`: optional injection hook for upstream transport; when `None`, connects directly over TCP/TLS to the pinned IP and upstream port with `Host` set to the `upstream_base` authority.
- `start()`: resolves and pins each route's upstream IP (validating `local` policy before binding/serving; raises `ValueError` on refusal or empty resolution) and starts the HTTP server.
- `stop()`: stops the server and closes the listening socket (idempotent).
- `port`: bound TCP port integer (available after `start()`).
- `stats()`: returns a dict of integer counters:
  - `requests_total`: total requests received
  - `requests_forwarded`: requests forwarded upstream
  - `requests_denied`: requests rejected with `403` or `404`
  - `requests_rate_limited`: requests rejected with `429`
  - `requests_oversized`: requests rejected with `413`
  - `responses_cut`: upstream responses cut/rejected for exceeding `max_response_bytes`
  - `request_bytes`: total forwarded request body bytes
  - `response_bytes`: total forwarded response body bytes
  - `tokens_used`: cumulative tokens parsed from upstream JSON `usage`

## Behavioral Rules

1. **Slot token auth**: Every request must carry `X-Slot-Token` matching `slot_token` via constant-time `hmac.compare_digest`. Missing or wrong token returns `403` and forwards nothing upstream.
2. **Source IP check**: Peer IP (normalizing IPv4-mapped IPv6 `::ffff:a.b.c.d` to `a.b.c.d`) must fall inside at least one CIDR in `allowed_sources`. Otherwise return `403` and forward nothing upstream.
3. **Routing & allowlist**:
   - Requests use `http://<bind>/<route-name>/<path>`. Missing or unknown `<route-name>` returns `404` and forwards nothing upstream.
   - `CONNECT`, path traversal (`..`, `%2e`, `%2f`, `%5c`, `\\`, `//`) return `403`.
   - At least one `(method, path_regex, allowed_query_keys)` entry in the matched route must match the method, full-match the route-relative path, and contain every query parameter key from the request URL. Otherwise return `403` and forward nothing upstream.
4. **Header stripping & injection**:
   - Strip `X-Slot-Token`, `Authorization`, `x-api-key`, `Cookie`, `Proxy-Authorization`, and any worker header whose name matches (case-insensitively) a key in `route.inject_headers`.
   - Strip hop-by-hop headers and set `Host` to the upstream authority.
   - Inject all `route.inject_headers` before sending upstream.
5. **Secret redaction**:
   - Neither `slot_token` nor any `route.inject_headers` secret value may ever appear in any response body or response header returned to the worker, in `stats()`, or in log output.
   - When redacting a non-streaming response body changes its byte length, `Content-Length` is updated to match the redacted body.
6. **Byte caps**:
   - Request bodies larger than `max_request_bytes` (via `Content-Length` or streamed bytes read) return `413` and are not forwarded upstream.
   - Non-streaming upstream response bodies larger than `max_response_bytes` return `502` to the worker and increment `stats()["responses_cut"]`.
7. **Request & token caps**:
   - Valid requests exceeding `max_requests` forwarded requests return `429` without forwarding upstream.
   - Upstream JSON responses containing a `usage` object update `tokens_used`: use `usage["total_tokens"]` (OpenAI style) if an `int`, else `usage.get("input_tokens", 0) + usage.get("output_tokens", 0)` (Anthropic style) when integers. Once `tokens_used >= max_tokens`, further requests return `429` without forwarding upstream.
8. **DNS-rebind pinning**:
   - Non-IP hostnames in `upstream_base` are resolved once during `start()` via `resolver`. Subsequent requests use the pinned IP and never re-call `resolver`.
   - If a hostname resolves to (or `upstream_base` specifies) a non-global IP (`not ip.is_global`, including loopback/RFC1918/link-local/CGNAT) and `route.local` is `False`, `start()` raises `ValueError` without leaving a listening socket open.
9. **Streaming (`text/event-stream`)**:
   - Responses with `Content-Type` starting with `text/event-stream` (case-insensitive) are forwarded chunk-by-chunk as chunks arrive (flushed immediately, not buffered until EOF).
   - Streamed bytes are redacted and counted toward `max_response_bytes`; if a stream exceeds `max_response_bytes`, forwarding stops immediately (no bytes past the cap sent), the connection is closed, and `responses_cut` is incremented.
