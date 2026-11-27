# OM-STRIP round 3 acceptance spec (S157, strict)

Source: Opus review B1/B2 (rev-opus-omstrip-REVIEW.md) and the strict reading for N2.
Offline; the proxy tests use the `mock_endpoint` fixture (tests/conftest.py).

| Group | Asserts |
|---|---|
| B1 | With strip_sampling on, a failing adapter on `/v1/messages/count_tokens` (with and without `?beta=true`) blocks: 502 and no upstream hit. Broken fold_system in both orders with strip_sampling; and a `[`x100000 body (RecursionError) on both paths. Mirrors `test_adapter_proxy_never_forwards_sampling_when_a_transform_fails`. |
| B2 | `chat_template_kwargs`, `thinking_budget`, `reasoning_effort`, `stop`, `max_completion_tokens`, `enable_thinking`, `reasoning`, `reasoning_budget` are removed by `strip_sampling`, by `adapt_body` on both paths, and by the proxy on both paths; every allowed key stays equal; messages pinned, count_tokens has no max_tokens. |
| N2 | `/v1/messages` with discovery failing (503, 404, empty data, no data key, model absent, no max_model_len, 0, string) is answered 502 and nothing is forwarded, whether the client sent max_tokens or not. With discovery working it is still pinned; count_tokens needs no discovery. |

N2 contradicts the locked `tests/om_strip/test_om_strip.py::test_removal_without_discovery_keeps_client_max_tokens`;
see TCR-STRIP-2 (wiki/briefs-2026-11-27/omlx/tcr-strip-2.md). The om_strip lock is not edited.

Red/green on 7036e6d: 47 red, 4 green (RecursionError on /v1/messages, which already blocks;
the pinned-with-discovery case; count_tokens without discovery; none of these is new behaviour).
