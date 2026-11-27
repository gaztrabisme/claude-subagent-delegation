# OM-PIN round 2 acceptance spec (S157)

Source: Opus review (B1, non-blocking note 1, max_tokens types) and Fable's review
(wiki/reviews/om-pin-fable.md) of OM-PIN at 7f48d1a. A new folder, so no lock is edited.

Method: each case takes a request body, turns it into a proxy record with the real
`lane_harness.request_record` (which logs `keys`, the sorted top-level keys, `model`,
`stream` and `sampling`, the latter only for lane_harness.SAMPLING_FIELDS), and drives
`smoke_lanes.evaluate("omlx", ..., max_model_len=N)`; the verdict is the check named
"forbidden sampling fields absent". Offline, no process, no network.

Clean body: model, stream, system, messages, max_tokens == max_model_len (4096).

| Group | Asserts |
|---|---|
| baseline | the clean body passes |
| B1 | `chat_template_kwargs: {}` passes; a string, list, null, 0, 1, 3.5, true, false, "", or a non-empty mapping with any key fails |
| max_tokens types | true, false, 4096.0, "4096", null, a list, a mapping fail at max_model_len 4096 |
| pin must be positive int | max_model_len 0 with max_tokens 0, -1 with -1, True with 1, 4096.0 or "4096" as the pin: fail |
| unlisted names | stop, stop_sequences, max_output_tokens, min_tokens, num_predict, logit_bias, Temperature, TOP_P, Max_Tokens, extra_body (nested top_k), options (nested temperature), and an arbitrary unlisted key fail |
| allowlist | tools, tool_choice, metadata and an empty chat_template_kwargs, alone and together, pass |

The proxy does record `keys`, so the "unlisted names" cases are written to pass only when
the check allowlists the body's top-level keys: model, messages, system, stream, tools,
tool_choice, metadata, max_tokens, and an empty chat_template_kwargs. A fix that only
extends the denylist cannot pass them (nested and cased names, and an arbitrary key).

Red/green on f777967: 24 red, 20 green. Green: baseline, empty chat_template_kwargs,
max_tokens wrong types (already handled), non-int pins, mapping chat_template_kwargs,
and the allowlisted keys (guards against an over-tight allowlist).
