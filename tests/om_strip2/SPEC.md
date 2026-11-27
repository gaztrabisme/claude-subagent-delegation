# OM-STRIP2 acceptance spec (S157, coordinator correction)

count_tokens generates nothing, so max_tokens is not allowed there at all: the client's
value (32000 or any other) must not pass, and none is pinned or added. `/v1/messages` stays
pinned to max_model_len. tests/om_strip only allowed the client value on count_tokens (its
count_tokens cases send no max_tokens), so it is untouched.

| Test | Asserts |
|---|---|
| `test_count_tokens_drops_any_client_max_tokens` | `adapt_body` on count_tokens, for strip_sampling alone and combined with fold_system in either order, with client max_tokens 32000, 1, the limit, 0, null, "4096", true: the forwarded body has no max_tokens |
| `test_count_tokens_without_max_tokens_gets_none_added` | none added, with or without a query; every other key kept equal |
| `test_messages_path_is_still_pinned` | /v1/messages with 32000 or no max_tokens forwards max_tokens == limit |
| `test_proxy_forwards_no_max_tokens_on_count_tokens_and_pins_messages` | through the real proxy: count_tokens upstream body has no max_tokens, messages body has the pin |
