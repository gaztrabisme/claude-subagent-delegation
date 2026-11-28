# ADP-1d (S177): llama.cpp context size for the strip_sampling pin

Written by a non-builder against round 2 build 37c2e98. Locked by `gates/adp1d.LOCK.txt`.

A llama.cpp `/v1/models` entry has no `max_model_len`; it has `meta.n_ctx` (served context) and
`meta.n_ctx_train` (trained context). Required, in order: `max_model_len` (oMLX, unchanged, wins
even when `meta.n_ctx` is present); else `meta.n_ctx` when it is a positive int and not a bool;
else the request is blocked with 502 and nothing reaches the upstream. `n_ctx_train` is never
used. A `meta` that is not an object, and a `meta.n_ctx` that is a bool, 0, negative, a float, a
string, null or a list, count as missing. `scripts/smoke_lanes.py::_model_max_len` reads the same
way.

`strip_sampling()` itself takes the limit as an argument and reads no model list, so the
"through strip_sampling" requirement is tested where the limit is chosen, in the proxy
(`AdapterProxy("strip_sampling", upstream)` posted to directly, and a Registry run whose child
goes through the relay). Whatever helper the fix adds for reading an entry is free.

Not covered: the smoke's call site (`provider == "omlx"` gating of `_model_max_len`) and its
`OMLX_UPSTREAM` constant; a live gpubox run.

Files: `test_llamacpp_pin.py`. Base (37c2e98): 5 red (the fallback via the proxy, a second n_ctx
value, a Registry run through the relay, and two smoke reads), 19 green guards (oMLX shape and
precedence, neither field, n_ctx_train alone, malformed meta, 8 bad n_ctx values through the
proxy, 5 through the smoke).
