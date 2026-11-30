# Security Review: P1b `BridgeProxy` (`src/subagent/bridge_proxy.py`)

Target: `src/subagent/bridge_proxy.py` against `tests/p1b_bridge_proxy/CONTRACT.md`, `tests/p1b_bridge_proxy/test_bridge_proxy.py`, and `wiki/status/isolation-design/SIMPLE-SHAPE.md` (r3 §4 item 5).

## Blocking Findings

1. **`Accept-Encoding: gzip` leaks unredacted secrets and defeats `max_tokens` (`L282-314`, `L349-381`, `L436-462`)**
   - `_filtered_request_headers()` does not strip `Accept-Encoding`, so `http.client` omits its default `Accept-Encoding: identity` and forwards the worker's header. `response.read()` returns raw compressed bytes; `_redact_bytes()` scans compressed binary for plaintext secrets (missing them), `_apply_usage()` fails `json.loads()` (`tokens_used` stays `0`), and `Content-Encoding: gzip` passes back to the worker.
   - **Hostile request:** `POST /llm/v1/messages HTTP/1.1` with `X-Slot-Token: <tok>` and `Accept-Encoding: gzip`. Any gzip upstream response echoing a key leaks it intact and charges `0` tokens.
   - **Fix:** Strip `Accept-Encoding`, force `Accept-Encoding: identity` upstream, and reject or decompress any encoded response before redaction and usage accounting.

2. **Secret redaction misses bare `Bearer`/`Basic` tokens in error responses, SSE line splits, and exception logs (`L336-351`, `L387-428`, `L464-484`)**
   - `_secret_values()` (`L464-474`) only records full `inject_headers` values (e.g. `"Bearer tok-fake-8888"`), not the bare credential (`"tok-fake-8888"`). Real upstreams echo the bare key in `401`/`403` JSON errors, which bypass `_redact_bytes()`.
   - `_stream_sse()` (`L406-409`) redacts each `readline()` in isolation with no cross-boundary overlap window, so any secret split across a newline (or across chunk boundaries once reads are bounded) leaks unredacted.
   - `_forward()` (`L336-351`) has no `except` handler; transport or `http.client.putheader` `ValueError` exceptions bubble to `BaseServer.handle_error()`, writing unredacted tracebacks/values to `stderr`.
   - **Hostile upstream response:** `HTTP/1.1 401` `{"error":"Incorrect API key: tok-fake-8888"}` (leaks bare key from `Authorization: Bearer tok-fake-8888`), or SSE `data: api-key-\nfake-9999\n`.
   - **Fix:** Also extract bare tokens after auth schemes (`Bearer `, `Basic `, `Token `, etc.) into `_secret_values()`; redact SSE with a sliding tail buffer (`max_secret_len - 1` bytes); catch `_forward()` exceptions and log redacted errors only.

3. **SSE streaming completely bypasses `max_tokens` (`L342-348`, `L387-428`)**
   - `_apply_usage()` is only called in the non-streaming path (`L363`), never in `_stream_sse()`. Streaming LLM calls never increment `tokens_used`.
   - **Hostile request:** `POST /llm/v1/messages HTTP/1.1` with `X-Slot-Token: <tok>` and `{"stream":true,...}`; worker burns unlimited tokens up to `max_requests`.
   - **Fix:** Parse SSE `data:` JSON frames (OpenAI `usage` and Anthropic `message_start`/`message_delta` `usage`) inside `_stream_sse()` and apply to `tokens_used`.

4. **TOCTOU race bypasses `max_requests` and `max_tokens` (`L237-245`, `L344`, `L353`)**
   - `_handle()` reads `requests_forwarded` and `tokens_used`, releases `proxy._lock` (`L237-240`), and increments `requests_forwarded` only *after* upstream responds (`L344`, `L353`). Under `ThreadingHTTPServer`, concurrent requests all pass the check.
   - **Hostile request:** Open 50 concurrent TCP connections sending `POST /llm/v1/messages` with `X-Slot-Token: <tok>` when `max_requests=2`; all 50 reach upstream.
   - **Fix:** Atomically reserve a request slot inside `with proxy._lock:` before `_forward()` (and cap concurrent in-flight requests per proxy).

5. **Negative `usage` from hostile upstream decrements `tokens_used` (`L446-462`)**
   - `_apply_usage()` adds signed ints directly to `tokens_used` without checking `>= 0`.
   - **Hostile upstream response:** `HTTP/1.1 200`, `Content-Type: application/json`, body `{"usage":{"total_tokens":-1000000}}` resets `tokens_used` below `max_tokens`.
   - **Fix:** Require non-negative integers (`total >= 0`, `inp >= 0 and out >= 0`) before adding.

6. **Unbounded `response.read()` and `response.readline()` OOM-crash the proxy (`L349`, `L406`)**
   - Non-streaming `_forward()` buffers the entire upstream body via `response.read()` (`L349`) before checking `max_response_bytes` (`L357`); `_stream_sse()` calls unbounded `response.readline()` (`L406`) before checking `max_response_bytes` (`L410`).
   - **Hostile upstream response:** Multi-GB JSON body or a multi-GB `text/event-stream` line with no `\n` OOMs the host proxy process for all slots.
   - **Fix:** Check `Content-Length` early and read at most `max_response_bytes + 1` bytes in bounded chunks; stream SSE with bounded `read1()`/`readline(limit)`.

7. **No client socket timeout and uncapped threads allow Slowloris FD/thread exhaustion (`L111-117`, `L167`, `L232`, `L424`)**
   - `_BridgeHandler` inherits `timeout = None` (infinite blocking read/write) and `ThreadingHTTPServer` spawns unbounded threads per accepted socket.
   - **Hostile request:** Open hundreds of TCP connections sending partial headers (`POST /llm/v1/messages HTTP/1.1\r\n` with no `\r\n\r\n`, even without a token) or `Content-Length: 4096` with 1 byte of body, then stall; pins threads/FDs forever and wedges the proxy for all slots.
   - **Fix:** Set a strict client socket timeout on `_BridgeHandler` and bound concurrent handler threads/connections.

8. **`upstream_base` path prefix dropped and allowlist bypassed via `;` query / percent-encoding (`L207-226`, `L326-327`)**
   - `L326-327` drops `urlsplit(route.upstream_base).path`, sending requests to the upstream root instead of the configured base path.
   - `L207-226` checks `_TRAVERSAL_TOKENS` only on raw `parts.path` (un-decoded), passes unnormalized percent-encoding (`%61`, `%3f`, `%252e`) and `/./` through, and validates queries with `parse_qsl()` (which ignores `;` delimiters).
   - **Hostile requests:** Against `upstream_base="https://api.example.com/base"` (`CONTRACT.md` L24), `POST /llm/v1/messages` hits unpermitted `/v1/messages` at root; `POST /llm/v1/messages?beta=1;admin=1` passes `allowed_query_keys={"beta"}` and forwards `;admin=1`; on wildcard/negative-lookahead regex routes (`r"/v1/(?!admin).+"`, `r"/v1/files/.+"`), `GET /llm/v1/%61dmin` or `GET /llm/v1/files/%252e%252e%252fadmin` passes `_TRAVERSAL_TOKENS` and `re.fullmatch`.
   - **Fix:** Join `upstream_base`'s base path onto `rel_path`; reject any `%` (or decode-then-normalize-then-re-check, rejecting `%25`, `%3f`, `%23`, `/./`, `..`), and reject `;` in query strings (or re-encode validated `(k, v)` pairs).

## Non-Blocking Notes

- **HTTPS SNI/cert verification broken with pinned IP (`L141`, `L331-332`):** `HTTPSConnection(pinned_ip, port)` validates the TLS certificate against the IP instead of `parts.hostname`, failing on real HTTPS upstreams; subclass `HTTPSConnection` to connect to the pinned IP while keeping `server_hostname=parts.hostname`.
- **Absolute-URI and `//` request-target acceptance (`L207-216`):** `POST //x/llm/v1/messages` bypasses the `"//"` check (parsed as `netloc`) and `POST http://evil/llm/v1/messages` is accepted instead of returning `403`/`400`. Require origin-form `self.path.startswith("/")`, empty `scheme`/`netloc`/`fragment`, and check `"//"` on raw `self.path`.
- **Chunked/malformed `Content-Length` silently forwarded as empty body (`L228-235`, `L276-280`):** Reject `Transfer-Encoding` (or decode chunked within `max_request_bytes`) and reject duplicate/negative/non-numeric `Content-Length` with `400`.
- **Header & startup hygiene (`L37-40`, `L122-144`, `L192-201`, `L301-305`):** Check source IP before token; use `headers.get_all("Connection")` so multiple `Connection` headers are stripped; validate `route.name` and `upstream_base` scheme in `start()`; use `IPv6Address.ipv4_mapped` in `_normalize_peer()`; explicitly guard `198.51.100.0/10` if Python <3.11.4.

## Verdict

**REVISE** — Blocking: B1 (`Accept-Encoding` secret leak + token-cap bypass), B2 (bare-key / SSE-split / traceback secret leaks), B3 (SSE `max_tokens` bypass), B4 (`max_requests`/`max_tokens` TOCTOU race), B5 (negative `usage` decrement), B6 (unbounded `read()`/`readline()` OOM), B7 (Slowloris missing timeout + uncapped threads), B8 (dropped `upstream_base` path prefix + `;`/percent-encoding allowlist bypass).
