# Security review: P1b BridgeProxy (round 2, 6dc862f), reviewer: Claude family

Scope: `src/subagent/bridge_proxy.py` (687 lines), tests `tests/p1b_bridge_proxy` and `tests/p1b_bridge_proxy_r2`. Tests: 22 passed. Ruff: 2 SIM105 (try/except/pass at L110 and L493), non-blocking as briefed.

## Verdict: REVISE (1 blocking)

Seven of Neon's eight items are closed. Item 8 is only partly closed: percent-decoded `?` and `#` still reach the upstream (C1). Everything else I tried was refused or bounded.

## Neon's 8 blocking items

| # | Item | Status | Evidence |
|---|---|---|---|
| 1 | Accept-Encoding leak / token bypass | CLOSED | `accept-encoding` stripped, `Accept-Encoding: identity` forced (L391, L410); any non-identity upstream `Content-Encoding` gives a fixed 502 (L459). Probe: worker `Accept-Encoding: gzip` reached upstream as `identity`. |
| 2 | Redaction: bare token, SSE split, traceback | CLOSED | `_secret_values` adds the bare token after a scheme (L667-669); SSE keeps a carry window (L531, L576); `_forward` catches all exceptions and sends a fixed 502 (L482). Probe: upstream echo of key in body and `X-Echo` header came back `[REDACTED]`; a `Location` header carrying the key was redacted. Residual: C4. |
| 3 | SSE bypasses max_tokens | CLOSED | `_account_sse_usage` per line (L571, L620). Cap is checked only at request start (see C3). |
| 4 | TOCTOU on max_requests | CLOSED | Slot reserved under lock before forward (L329-335). Probe: 30 concurrent, `max_requests=2` gave 2x200 and 28x429, `requests_forwarded=2`. |
| 5 | Negative usage | CLOSED | `_usage_tokens` requires non-negative non-bool ints, bounded 1e9 (L36-58). |
| 6 | Unbounded read | CLOSED | Chunked reads capped at `limit+1` (L471-481); SSE `readline(64 KiB)` and byte budget (L566-592). Probe: infinite SSE cut at 5198 bytes, `responses_cut=1`. |
| 7 | Slowloris, thread cap | PARTLY CLOSED | Socket timeout and a 64-connection semaphore exist (L95-134), and a stalled client is dropped. The timeout is per recv, not total, so a drip holds a slot forever (C2). |
| 8 | Base prefix, `;`, percent-encoding | PARTLY CLOSED | Base prefix is joined (L435); `;` in query denied (L301); `%2e`, `%2f`, `%5c`, `%25`, `//`, `/./` all denied. But `%3f` and `%23` decode into the forwarded path (C1). |

## Findings

| ID | Sev | Location | What goes wrong | Repro | Fix |
|---|---|---|---|---|---|
| C1 | BLOCKING | bridge_proxy.py L291, L314, L436 | The path is percent-decoded once, then the decoded `rel_path` is forwarded verbatim. `%3f` becomes `?` and `%23` becomes `#` in the upstream request line. The query-key allowlist (checked on `parts.query` only) is bypassed. The path regex also sees the injected text, so any permissive route regex (`[^/]+`, `.+`) lets it through. | Route `GET /v1/models/[^/]+` with no query keys allowed: `GET /llm/v1/models/x%3fadmin=1` reached upstream as `/base/v1/models/x?admin=1` (200). `%23frag` reached upstream as `/base/v1/models/x#frag`. | Forward the raw path, not the decoded one, and reject any `%` outside an unreserved-only allowlist. Or reject decoded `?`, `#`, `;` and control characters, and re-quote the path before forwarding. |
| C2 | non-blocking | L125-126, L324 | `client_timeout` is a per-recv timeout, so one byte every (timeout minus epsilon) holds a connection slot indefinitely. | `client_timeout=1.0`, `max_connections=4`: 4 sockets dripping 1 byte per 0.6 s for 4 s kept the cap full; a fifth client got 503 until they closed. Pure stalls were dropped correctly. | Add an absolute per-request deadline for headers and body (e.g. a monotonic check in a reader loop). Non-blocking only because the proxy is per-slot (`slot_token` is singular); if one proxy ever serves several slots it becomes blocking. |
| C3 | non-blocking | L329-335, L507 | `max_tokens` is checked only between requests and counted after the response. Up to `max_connections` concurrent requests all pass the check with `tokens_used=0`, and one request's own `max_tokens` field is uncapped. Overshoot is bounded by `max_requests` and connection cap, not by `max_tokens`. | Open 64 concurrent calls with a huge body `max_tokens`. | Reserve estimated tokens at admission (parse and clamp the body's `max_tokens`) and settle at the end. Document the soft cap if kept. |
| C4 | non-blocking | L655-687 | Redaction is exact-bytes only. A key echoed base64, JSON-escaped, URL-encoded or reversed passes. A secret split by more than 3x its length of newlines passes the SSE carry window (L536). Only reachable through an upstream that reflects request headers. | Upstream echoes `base64(key)`. | State it as accepted residual; optionally also redact base64 and URL-encoded forms. |
| C5 | non-blocking (functional) | L444 | For HTTPS the connection is made to the pinned IP with `HTTPSConnection(ip, port)`. Certificate verification and SNI use the IP, so every real HTTPS upstream fails closed (502). No security hole, but the proxy cannot reach a real provider. Neon flagged this too. | Any `https://api.example.com` route. | Subclass `HTTPSConnection`: connect to the IP, wrap the socket with `server_hostname=hostname`. |
| C6 | non-blocking | L286-290 | Absolute-form targets (`GET http://evil/llm/...`) and `//host/llm/...` are accepted; the authority is ignored, so no upstream escape. The `//` check runs on `parts.path`, not on the raw target, so it does not do what it looks like. | `GET http://evil.example/llm/v1/models/x` gave 200 to the configured upstream only. | Require `self.path.startswith("/")` and check `//` on the raw target. |
| C7 | non-blocking | L404-407 | Worker headers pass through unless named in the strip set. `X_Api_Key` (underscore) is forwarded and some frameworks normalise it to `x-api-key`; also `Forwarded`, `X-Forwarded-*`. Worker cannot override the injected header (the real one is sent too). | Header `X_Api_Key: w2` seen at upstream. | Switch to a header allowlist (Content-Type, Accept, anthropic-version, anthropic-beta, User-Agent). |
| C8 | non-blocking | L320-324, L374-376 | `Transfer-Encoding: chunked` request bodies are not decoded: the body is forwarded as empty and the chunk bytes are left unread. Malformed or duplicate `Content-Length` is silently taken as the first value or 0. Protocol is HTTP/1.0, so no pipelining or smuggling. | POST with `Transfer-Encoding: chunked` forwarded with an empty body; when CL is also set, the chunk framing is forwarded as the body. | Reject TE and malformed or duplicate CL with 400. |
| C9 | non-blocking | L329-341 | Authenticated requests that are denied (403/404) or oversized do not count toward `max_requests`; a worker can burn proxy CPU without limit. | Loop of denied calls. | Count them against a separate denial cap, then close. |
| C10 | non-blocking | L119-134 | Cosmetic: upstream `Server`/`Date` headers are forwarded in addition to the proxy's own (duplicate `Server`/`Date` in the 302 probe). | Redirect probe. | Skip `server` and `date` in `headers_out`. |
| C11 | non-blocking | L110, L493 | Ruff SIM105 (known). | `ruff check` | `contextlib.suppress`. |

## Probes run (all in /private/tmp/claude-501/p1b-probe/, local proxy plus fake upstream on 127.0.0.1, dummy key)

| Probe | Result |
|---|---|
| CRLF via `%0d%0a` in path | 502 fixed body, upstream not hit |
| `%3f` query injection | PASSED THROUGH to upstream as `?admin=1` (C1) |
| `%23` fragment | PASSED THROUGH as `#frag` (C1) |
| `%2e%2e`, `%2f`, `%252e`, `..`, `//` in path | 403 each |
| `//evil/llm/...` | 404 |
| Absolute-form `http://evil/llm/...` | 200 to configured upstream only, authority ignored (C6) |
| `;` in query, `%62eta=1&admin=1` | 403 each |
| `/llm/../x`, unknown route | 403, 404 |
| CONNECT | 403, nothing forwarded |
| No token | 403 |
| Duplicate `Host` headers | upstream received only the proxy's own `Host: 127.0.0.1:<port>` |
| Worker `Authorization`, `X-Api-Key`, `Cookie`, `Accept-Encoding: gzip`, `Connection: x-api-key`, `Transfer-Encoding` | all stripped; injected key set once; `X_Api_Key` passed (C7) |
| Upstream echoes key in body and `X-Echo` header | both `[REDACTED]`, no leak |
| Upstream 302 with key in `Location` | redacted, not followed |
| Folded header (`X-F: a\r\n b: c`) | forwarded as one folded header, no new header created |
| TE/CL conflict, duplicate CL, negative CL | no smuggled second request; HTTP/1.0 closes after one request; body handling per C8 |
| `Content-Length: 99999999999` | 413 before read |
| Lowercase method `get` | 501 |
| 70 KB header, 200 headers | 431 each |
| HTTP/0.9 | 403 |
| Slowloris stall with no bytes | slots freed after timeout |
| Slowloris drip | slots held (C2) |
| Connection cap full | 503 for the extra client, recovers when sockets close |
| SSE with no end, `max_response_bytes=5000` | cut at 5198 bytes, `responses_cut=1` |
| 30 concurrent, `max_requests=2` | exactly 2 forwarded |
| DNS rebind (resolver returns 127.0.0.1 then 169.254.169.254) | resolver called once; upstream connection went to the pinned IP |
| Non-global `upstream_base` (127.0.0.1, 10.x, 169.254.x, ::1, ::ffff:10.x) with `local=False` | all refused at `start()` |
