# OM-STRIP acceptance spec (S157)

Live finding (OM-PIN smoke): the claude CLI's requests carry `context_management` and
`output_config` (its effort); `strip_sampling` forwarded both. The S157 rule allows only
`max_tokens` pinned to `max_model_len`. Offline: a fake upstream on loopback, the real
adapter proxy, `smoke_lanes.evaluate`.

Live-shaped body: model, messages, system, tools, tool_choice, metadata, stream,
max_tokens (32000), output_config {effort}, context_management {edits}.

| Group | Asserts |
|---|---|
| `strip_sampling` | both keys removed (together and each alone); model, messages, system, tools, tool_choice, metadata, stream kept equal; max_tokens pinned to the limit; with no discovered limit the client max_tokens stays; older sampling keys (temperature, top_p, top_k, thinking) still stripped; input not mutated |
| `adapt_body` | `/v1/messages?beta=true` strips both and pins; `/v1/messages/count_tokens` (which the adapter proxies, but strip_sampling skips today) strips both and the older sampling keys, keeps the allowed keys, and does not add max_tokens |
| proxy | the live body reaches the upstream without the two keys, max_tokens == max_model_len from /v1/models; count_tokens likewise |
| smoke check | the body the proxy forwards, recorded with `lane_harness.request_record`, passes "forbidden sampling fields absent" at that max_model_len |

Red/green on fuse b0557ea: 12 red, 1 green (the no-mutation test, a guard).
