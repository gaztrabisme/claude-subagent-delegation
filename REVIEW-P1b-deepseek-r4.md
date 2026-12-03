# Security Review — P1b `BridgeProxy`, round 4 (`2db8643`)

Reviewer: DeepSeek (security, read-only). Target: `src/subagent/bridge_proxy.py` @ `2db8643`; diff `ce7940a..2db8643`. Read: `REVIEW-P1b-deepseek-r3.md`, `REVIEW-P1b-claude-r3.md`, `tests/p1b_bridge_proxy_r6/test_round6.py` (header and cases), `tests/p1b_bridge_proxy/CONTRACT.md`, `SIMPLE-SHAPE.md` §4.5. I ran direct `_parse_json_body`/`_declared_tokens` probes (no loopback); the 333/333 host count is the coordinator's. No source or test edits.

## D3-1: CLOSED

With a route `default_max_tokens=1`, at `2db8643`:

- `{"generation_config":{"max_output_tokens":1000000}}` -> `1000000` (the r3 repro; was 1).
- `{"generationConfig":{"maxOutputTokens":10,"candidate_count":1000}}` -> `10000` (the r3 repro; was 10).
- `{"generationConfig":{"maxOutputTokens":1000000}}` -> `1000000`; mixed top-level/nested caps take the max (`{"max_tokens":5,"generation_config":{"max_output_tokens":1000000}}` -> `1000000`, nested `candidate_count` multiplies).
- Normalised duplicates are refused before forwarding: `{"max_tokens":5,"maxTokens":1000000}` -> `None` (400); same for `generationConfig`/`generation_config` at top level and `maxOutputTokens`/`max_output_tokens` nested.

`_CAP_FIELDS`, `_MULTIPLIER_FIELDS` and `_GEN_CONFIG_KEY` are now normalised (`_norm_key`, lower + strip `_`/`-`), and `_scan_token_object` scans the generation-config object by that key. r6 locks five generation-key spellings x six cap spellings, multipliers, value validation and duplicates. The proto3 alias class reported in D3-1 is closed.

## New-diff review

| ID | Blocking | Location | Finding |
|---|---|---|---|
| D4-1 | no | `bridge_proxy.py:37-39,115-168` | The scheme covers aliases of the four enumerated cap names, not every cap name a provider reads. `{"max_tokens_to_sample":1000000}` and `{"n_predict":1000000}` both declare `1` (route default) and forward unchanged. `max_tokens_to_sample` is read by Anthropic's legacy Text Completions (`POST /v1/complete`) and Bedrock Anthropic text bodies; `n_predict` by llama.cpp's native `POST /completion`. Reachable only if a route allowlists such a path; the planned v1 routes (Anthropic `/v1/messages`, OpenAI chat/responses, Gemini `:generateContent`) use enumerated names. Overshoot is bounded by the provider's output/context limit x `max_requests`, so non-blocking under the agreed budget-control bar. Fix: pin the cap-name set in the route contract, or refuse legacy/native completion paths at `start()`. |

- **Duplicate check:** no dodge found for provider-read names. Same-name duplicates hit `_no_duplicate_keys` (400); different spellings normalise together within one object, top level or nested, and are refused; cross-object variants are max-counted, not under-counted. Trailing-space and Unicode-dash lookalikes are not read by any provider parser, so they are not a bypass; Unicode case folds that do normalise (Kelvin sign in `maxtokens`) over-count.
- **Exceptions:** no new raising path. `_declared_tokens` sees only JSON dicts (str keys, type-checked values) and runs before `_try_reserve`; a hypothetical failure would leave no reservation, not leak one. `base*mult` is a Python int (<= 2**128) compared under the lock.
- **D3-2..D3-8:** unchanged; still recorded, not re-listed.

## Verdict

**APPROVE.** D3-1 is closed and the r3 repros now reserve correctly. D4-1 is a residual name-set limit, unreachable on the planned routes and bounded if reached; no new blocking harm, duplicate dodge or exception path was found.
