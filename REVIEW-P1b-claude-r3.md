# Security review: P1b BridgeProxy (ce7940a), Claude family, pass 3

Probes: /private/tmp/claude-501/p1b-probe2/p.py (re-run) and p3.py (new), local fake upstream, dummy key. Suite count (151) taken from the coordinator, not re-run; the p.py re-run reproduces the r2 results below.

## Verdict: APPROVE (no blocking findings)

## Earlier findings

| ID | Status | Evidence |
|---|---|---|
| C2-1 other cap keys | CLOSED | `max_completion_tokens` / `max_output_tokens` 1e6 now 429, nothing forwarded. `generationConfig.maxOutputTokens` and `n` / `candidateCount` multiply as per r5 (`{"max_tokens":5,"n":100}` reserved 500). |
| C2-2 unparseable / BOM / UTF-16 / huge-int / gzip | CLOSED | All 400, no upstream hit, nothing reserved: 4400-digit int, BOM, UTF-16, NaN, list body, dup keys (top and nested), trailing bytes, int 2**64+1, 1e999, 5000-deep nesting, lone surrogate. gzip request body gives 415. |
| C2-3 non-dict body | CLOSED | list body 400. |
| Reservation lifecycle (r2) | STILL HOLDS | 30 concurrent x 100 vs cap 1000: 10 admitted, 20 refused. Mid-stream and pre-response client disconnect: reserved 0, used 200. SSE usage 777 vs reservation 50 reconciles, next call 429. |

Because the forwarded body is now the re-serialised parsed object (`{"max_tokens":500}` goes out as `{"max_tokens":500}`, reserved 500, Content-Length 18 matching the 18 bytes sent, also with surrounding whitespace), JSON parser differentials on the keys the proxy counts are gone: the upstream reads exactly what the proxy counted. Non-ASCII bodies forward as UTF-8 with a correct length.

## New findings (all non-blocking, bounded by upstream max output x max_requests)

| ID | Sev | Location | What | Repro | One-line fix |
|---|---|---|---|---|---|
| C3-1 | non-blocking | `_declared_tokens` | Cap keys are matched case-sensitively. An upstream that binds JSON keys case-insensitively (Go `encoding/json`, ASP.NET Core, Jackson with the option) reads `MAX_TOKENS` or `Max_Tokens`. `{"MAX_TOKENS":999999}` reserved the route default (10); `{"max_tokens":1,"Max_Tokens":999999}` reserved 1; both forwarded verbatim. Only matters for Go/.NET gateways in front of a provider. | p3.py "case MAX_TOKENS", "case+exact" | Refuse (400) any key, at top level and in `generationConfig`, that equals a cap/`n`/`candidateCount` name only after lower-casing. |
| C3-2 | non-blocking | `_declared_tokens` | Gemini REST also accepts snake_case: `generation_config.max_output_tokens`, `candidate_count`. Reserved the default (10) for a 999999 request. Also `best_of` (legacy OpenAI completions) is not a multiplier. Only for Gemini or legacy-completions routes. | p3.py "gemini snake", "best_of" | Refuse unknown aliases (`generation_config`, `max_output_tokens` nested, `best_of`, `num_return_sequences`) on routes that do not need them, or make the cap-field set a Route option. |
| C3-3 | non-blocking | post-forward block, redact before `_settle` on the JSON path | `_redact_bytes` runs before `_settle`; if it raised, the reservation would stay until the proxy ends (bounded, fail closed). Not reproduced; no raising path found (usage extraction catches ValueError/RecursionError). | n/a | Settle in a `finally`. |
| C3-4 | non-blocking | r5 contract | Input tokens are not reserved: recorded residual, bounded by `max_request_bytes` x `max_requests`. Agreed, not re-opened. | n/a | none |

## Probes run

Re-run of p.py (all r2 probes) plus p3.py: unicode-escaped key, whitespace variants, case variants (alone and next to the exact key), Gemini camel and snake, `best_of`, `n`, non-ASCII body and Content-Length, lone surrogate, float cap, 2**64 and 2**64+1 ints in non-cap fields, nested duplicate key, trailing garbage, `-0`, 1e999, 5000-deep nesting, and final `_tokens_reserved` check (0).
