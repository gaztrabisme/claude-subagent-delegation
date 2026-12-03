# Security review: P1b BridgeProxy delta ce7940a..2db8643, Claude family, pass 4

Scope: `git diff ce7940a 2db8643 -- src` (normalised cap and multiplier key matching). Probes: /private/tmp/claude-501/p1b-probe2/p4.py (new) and p.py (re-run). Suite count (333) from the coordinator, not re-run.

## Verdict: APPROVE (no blocking findings)

## Earlier findings

| ID | Status | Evidence |
|---|---|---|
| C3-1 case variants | CLOSED | `MAX_TOKENS` 999999 now 429 (counted). `MaxTokens` / `max-tokens` alone counted (reserved 500). `max_tokens` plus `Max_Tokens` or `maxTokens` in one object: 400 (duplicate spelling refused), nothing forwarded. |
| C3-2 snake_case / `best_of` | CLOSED | `generation_config.max_output_tokens` 999999: 429. `generationConfig` plus `generation_config`: 400. `candidate_count` 50 x 5 reserved 250. `best_of` 100 x 5 reserved 500. `max_new_tokens` counted. Duplicate spelling inside `generationConfig`: 400. |
| Lifecycle (r2/r3) | UNCHANGED | `_try_reserve`/`_forward`/`_settle` not touched by the diff. Re-run: 30 concurrent gives 10 admitted and 20 refused; disconnects leave reserved 0; SSE usage reconciles. |

## New code check

- Duplicate detection covers every key in the object (not only cap keys), so a cap key cannot hide behind a second spelling; over-refusal of unrelated colliding keys (`a_b` plus `ab` gives 400) is harmless.
- Non-dict `generationConfig` is refused 400; float `n` 400; no new exception path (only ValueError-free dict iteration and `str` methods; payload keys are always `str` after `json.loads`).
- Multiplier handling: top-level `n` multiplies nested caps (`n=10` x 7 reserved 70); max over spellings is used, never a smaller one.

## Findings

| ID | Sev | Location | What | Repro | One-line fix |
|---|---|---|---|---|---|
| C4-1 | non-blocking | `_norm_key` | Normalisation is `lower()` plus stripping `_` and `-`. Go's `encoding/json` folds keys with Unicode simple folding, where `ſ` (U+017F) matches `s` and the Kelvin sign matches `k`; `"max_tokenſ"` is not recognised here (reserved the default 10) yet a Go upstream would read it as `max_tokens`. Only matters for a Go upstream that binds case-insensitively; overshoot is bounded by upstream max output x max_requests. | p4.py "kelvin/long-s key": 200, `tokens_used`=10, body forwarded verbatim | Normalise with `unicodedata.normalize("NFKC", key).casefold()`, or refuse any non-ASCII key whose ASCII-folded form is a cap/multiplier name. |
| C4-2 | non-blocking | `_CAP_FIELDS` | Provider-specific nested caps beyond `generationConfig` (for example Ollama `options.num_predict`) are not counted. Same class as before, only for such routes. | n/a | Make the cap-field set a Route option when such a route is added. |
