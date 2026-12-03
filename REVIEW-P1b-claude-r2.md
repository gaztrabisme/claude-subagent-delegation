# Security review: P1b BridgeProxy (round 3 code, 399199e), reviewer: Claude family, pass 2

Tests: `tests/p1b_bridge_proxy{,_r2,_r3,_r4}`: 88 passed. Probes: /private/tmp/claude-501/p1b-probe2/p.py (local fake upstream, dummy key).

## Verdict: REVISE (2 blocking)

C1 and D1 are closed. D2 is only closed for the `max_tokens` field: the declared spend can still be dodged (C2-1, C2-2). Reservation, reconciliation, concurrency and disconnect handling are sound.

## Earlier findings

| ID | Status | Evidence |
|---|---|---|
| C1 / D1 (decoded `%3f`/`%23` injection) | CLOSED | Decoded path is refused if it contains `%`, `?`, `#`, `;`, control chars (L396-398). Probes, all 403 and no upstream hit: `%3fadmin=1`, `%3F`, `%23f`, `%3b`, `%0d%0a`, `%00`, `%253f`, `%25`, `%7f`. `%80` and `%20y` give 502 with no upstream hit (fail closed). Allowlist runs before the char check, so a permissive regex no longer matters. |
| D2 (token cap post-hoc) | PARTLY CLOSED | Atomic reserve before forwarding works: 30 concurrent requests declaring 100 against cap 1000 gave 10x200, 20x429, `tokens_used`=1000 mid-flight and at the end. Oversize/502 and dropped upstream keep the reservation. SSE without usage keeps it (200). SSE `usage` 777 vs reservation 50 reconciles to 777 and the next call is 429. Huge `max_tokens` (1e30) gives 429; float `100.0`, bool, negative, null, string give 400. Gaps: C2-1, C2-2. |
| D3 (request Content-Encoding forwarded) | OPEN, folded into C2-2 | A gzip body with `Content-Encoding: gzip` was forwarded unchanged, reserved at the route default (10). |
| D4-D11, C2-C10 | unchanged, non-blocking as before | Not re-litigated. C7-class (underscore header, `Forwarded`) unchanged. |

## New findings

| ID | Sev | Location | What | Repro | One-line fix |
|---|---|---|---|---|---|
| C2-1 | BLOCKING | bridge_proxy.py L52-60 (`_declared_tokens`) | Declared spend reads only `max_tokens`. OpenAI-style `max_completion_tokens` (which takes precedence upstream) and Responses-style `max_output_tokens` are ignored. A worker sends `{"max_tokens":1,"max_completion_tokens":1000000,"stream":true}`; the proxy reserves 1 (or the route default), the upstream bills up to 1M. With a stream that has no usage frame the reservation stands, so this repeats up to `max_requests` with `tokens_used` barely moving. | Probe: body `{"max_completion_tokens":1000000}` -> 200, `tokens_used`=10 (route default). Same for `max_output_tokens`. | Declared = max of every present cap key (`max_tokens`, `max_completion_tokens`, `max_output_tokens`), each validated as a non-negative int; refuse (400) a bool/float value in any of them. |
| C2-2 | BLOCKING | L52-60, L368-410, header strip set | Declared spend is derived by Python's JSON parser, but the upstream sees the raw bytes. Any body Python rejects falls to the route default (locked behaviour), yet a real upstream may accept it. Bypasses that reached the upstream with a 10-token reservation: (a) `{"max_tokens":999999,...}` plus a 4400-digit integer elsewhere (Python 3.11+ `int` digit limit raises ValueError; Node, Go and Rust parse it); (b) `Content-Encoding: gzip` request body (header is forwarded, D3); (c) UTF-16 or BOM-prefixed JSON (decoded as invalid UTF-8 here). Duplicate keys are safe (Python takes the last, and `{"max_tokens":1,"max_tokens":999999}` gave 429). | Probe `bigint-4301-digits`, `gzip req body`, `bom`, `utf16`: all 200, `tokens_used`=10. | (1) Strip `content-encoding` and refuse any non-identity request encoding (4xx, no reservation). (2) For a non-empty body that fails to parse, refuse 4xx if the raw bytes contain `max_` (or any cap-key name), or forward a re-serialised canonical body only when parsed. Locked r4 uses only `not json` / `\xff\xfe\x00`, so (1) and the `max_` scan need no test change; refusing all non-empty unparseable bodies would need a TCR. |
| C2-3 | non-blocking | L56-60 | A top-level JSON list or non-dict body also falls to the default. Same class as C2-2 but upstreams rarely read caps from a list. | Probe `toplevel-list` -> 200, default. | Refuse non-dict JSON bodies on non-GET. |
| C2-4 | non-blocking | L260-265, L277-282 | Reconciliation lets actual usage exceed the cap (777 vs cap 100): overshoot is bounded by one response per in-flight slot (<= `max_connections`), then all further requests are 429. Acceptable as documented soft overshoot. | Probe sse usage 777. | Document it. |
| C2-5 | non-blocking (functional) | L383-385 | A bodyless GET on a route with no `default_max_tokens` is refused 400 (by contract), so any GET route needs a default and each GET consumes it from the budget. | r4 `test_c_bodyless_get_refused_without_default`. | Config note, or default 0 for GET routes. |
| C2-6 | non-blocking | L549-552 | `Accept-Encoding: identity` is forced but a Content-Encoding on the upstream response with `identity` is still the only accepted value: fine. SSE `usage` lines are summed (Anthropic `message_start` plus `message_delta`; OpenAI cumulative chunks overcount). Overcount fails closed. | n/a | none. |

## Reservation lifecycle (checked)

- Every exit from `_forward` settles exactly once (`_settle` guard): normal JSON, oversize 502, encoded 502, SSE complete, SSE cut, exception path.
- Client disconnect mid-SSE and before the response (upstream blocked then client closed): `_tokens_reserved`=0, `_tokens_used`=200 (reservation stands, bounded, no leak).
- Reservation and request slot are taken in one lock (`_try_reserve`); refusals (400, 403, 413, 429) reserve nothing (`tokens_used`=0 in each probe).

## Probes run (/private/tmp/claude-501/p1b-probe2/p.py)

Body variants (int, float 100.0, bool, negative, 1e30, null, string, `max_completion_tokens`, `max_output_tokens`, duplicate keys, 4400-digit int, NaN, BOM, UTF-16, list, 100k-deep nesting (413 by size)); gzip request body; 30 concurrent reservations near the cap; usage smaller and larger than the reservation (JSON and SSE); SSE with no usage; client disconnect mid-stream and pre-response; 11 encoded-delimiter paths. Earlier probes in p1b-probe/ not re-run (no code path they covered changed except the path checks above).
