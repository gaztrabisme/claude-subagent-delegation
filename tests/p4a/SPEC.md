# P4a acceptance tests: BridgeProxy multi-auth and Gemini metering

Source: `wiki/status/p4/DESIGN.md` sections 1 (C1, C4, C8), 2 (BridgeProxy) and 3 (P4a), and
`wiki/status/p3b-agy/SPIKE.md` (agy sends `POST /v1beta/models/<model>:streamGenerateContent?alt=sse`
with its key in `x-goog-api-key`, and nothing in `Authorization` or `X-Slot-Token`).

Writer: Claude Opus (tests only). These files are locked by `gates/P4A.LOCK.txt`; a builder changes
them only through a test change request. All sockets are on 127.0.0.1; the "real" upstream keys are
obvious fakes (`FAKE-gemini-upstream-key-not-real-0000`); no network and no secret is needed.

## Public surface the builder adds

- `BridgeProxy(..., api_key_header: str | None = None, ...)`, a keyword argument, stored as
  `proxy.api_key_header`. `None` (the default) means off.
- Accepted values: exactly `"x-goog-api-key"` (gemini route) and `"x-api-key"` (deepseek route, added
  from L-DSH0; matching may be case-insensitive). Any other value (`authorization`, `x-slot-token`,
  `host`, `cookie`, `proxy-authorization`, `api-key`, lookalikes) raises `ValueError` at construction.
  One option, one value per proxy.
- `AppleContainerBackend.bridge_proxy(vm, routes, ..., api_key_header="x-goog-api-key")` passes the
  option through; without it the proxy has `api_key_header is None`. `bearer_auth` stays `True` and
  the single-route `default_route` rule is unchanged.

## 1. Authentication (test_auth.py)

- With the option on, `x-goog-api-key: <slot token>` (any header-name case) authenticates. It does not
  depend on `bearer_auth`.
- The value is compared with `hmac.compare_digest` (the test spies on `hmac.compare_digest` as the
  module attribute, which is what `bridge_proxy.py` already calls).
- Order: a present `X-Slot-Token` decides; else, with `bearer_auth`, a present `Authorization` decides;
  else the api-key header decides. A wrong credential earlier in the order is not rescued by a right one
  later (matches the locked P2 r2 case `X-Slot-Token: wrong` + `Bearer <token>` → 403).
- 403, nothing forwarded: the header absent, empty, wrong, a prefix or suffix of the token, carrying a
  `Bearer ` scheme, repeated (even twice the right token), the token in `x-api-key` (when the option is `x-goog-api-key`) or a lookalike header
  name, the token in the `?key=` query, or a source address outside `allowed_sources`.
- With the option off, the token in `x-goog-api-key` gets 403 and the old two ways still work.
- Not pinned: a right `X-Slot-Token` together with a wrong `x-goog-api-key` (the header is stripped
  before forwarding either way).

## 2. Forwarding (test_forwarding.py)

- The upstream request keeps the path and `?alt=sse`, and carries the route's injected key exactly once.
- No header name or value, and not the path, carries the slot token.
- A client `x-goog-api-key` and `x-api-key` are always stripped, whichever credential authenticated
  and whether or not the route injects that name, and also when the option is off.

## 3. Redaction (test_redaction.py)

- The injected key never reaches the worker: not in a JSON body (200, 400, 403), not in a response
  header, not in SSE whole, split across two TCP writes at several offsets (close-delimited and
  HTTP-chunked upstream), split byte by byte, or split by a bare `\n` or `\r\n`.
- Not pinned: a key split across two separate SSE events (a byte matcher cannot see that; the residual
  is the accepted exfiltration-through-model-calls one in DESIGN section 5).

## 4. Allowlist (test_forwarding.py)

- With the Gemini route (`POST /v1beta/models/[A-Za-z0-9.\-]+:streamGenerateContent`, query `{alt}`):
  `?key=` (any value, any case), any query key beyond `alt`, `:generateContent`, the model list and other
  resources get 403 and reach nothing; each case first proves the same credential works on the allowed
  request.
- `CONNECT` to any target gets 403 with either credential and reaches nothing.

## 5. Metering (test_metering.py)

- Gemini SSE: `usageMetadata.totalTokenCount` is cumulative, so `stats()["tokens_used"]` settles to the
  LAST valid value of the stream (9163 for 9142, 9150, 9163), not the sum. Chunks without usage after
  it do not change it. Each request adds its own last value (120 + 260 = 380). The token cap then sees
  the real use, so a following request is not refused as if the sum had been spent.
- A `totalTokenCount` that is not a non-negative int within the existing usage bound (string, bool,
  negative, 10**12, null, float) is ignored: the reservation (2048 = `generationConfig.maxOutputTokens`)
  stands. The test event carries no other counts, so no fallback arithmetic is assumed.
- Anthropic SSE still sums: `message_start` (30 + 1) plus `message_delta` (25) = 56, with the option
  on or off (as P1b r2 pinned).

## 6. Default cap (test_metering.py)

- A body with no cap field is forwarded (not 400) and reserves the route's `default_max_tokens`
  (4096): with `max_tokens=4095` it gets 429 and reaches nothing, with 4096 it goes through; a
  following Gemini usage settles to its last total. Whether the proxy also writes the cap into the
  forwarded body is not pinned.

## 7 and 8. Claude path and vm pass-through (test_claude_and_vm.py)

- Through `backend.bridge_proxy` (fake `container`, as in P2 r2), with the option off and on:
  `Authorization: Bearer <token>` to `/v1/messages` reaches upstream with the real `x-api-key`, no
  `Authorization`, `X-Slot-Token` or `x-goog-api-key`; the P2 r2 refusals are unchanged; the route
  prefix with `X-Slot-Token` still works.
- `backend.bridge_proxy(..., api_key_header="x-goog-api-key")` returns a proxy with that option, which
  then accepts the slot token in `x-goog-api-key` and forwards the real key only; without the option it
  refuses that header.

## 9. `x-api-key` for the deepseek route (test_x_api_key.py)

Added after live probe L-DSH0 (`wiki/status/p4/L-DSH0.md`): dsh in a container speaks the Anthropic
Messages protocol, `POST <base>/v1/messages` with SSE, key in `x-api-key`, no Bearer.

- For each value, the slot token is accepted only in the configured header: with `x-api-key` set, a
  token in `x-goog-api-key` is 403, and the reverse. With the option off, both are 403.
- With `x-api-key`: absent, empty, wrong or duplicated header is 403; a wrong `X-Slot-Token` or wrong
  Bearer earlier in the order is not rescued.
- The client's `x-api-key` (and `x-goog-api-key`) is stripped; the route injects the real key in
  `x-api-key` exactly once; other headers such as `anthropic-version` pass; no slot token is forwarded.
  If the route injects a different header, the client `x-api-key` is still stripped.
- Metering on that route is the existing Anthropic SSE summing (30 + 1 + 25 = 56), unchanged.
- The real key is redacted from SSE split across HTTP chunks.
- `backend.bridge_proxy(..., api_key_header="x-api-key")` passes it through and the started proxy works.

## Running

```sh
uv run pytest -q tests/p4a
```
