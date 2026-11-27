# G1p round 2 (coordinator): exact-id pricing

4. **More prices, same source.** `[models.claude-opus-5-5]`: `input = 4.00`, `output = 20.00`, `cache_read_multiplier = 0.05`.
   `[models.claude-sonnet-5-5]`: `input = 2.00`, `output = 10.00`, `cache_read_multiplier = 0.05`. Source: the claude-api
   skill's "Current Models" table (Opus 5.5 $4 / $20, cache reads $0.20; Sonnet 5.5 $2 / $10, cache reads $0.10) and
   `shared/prompt-caching.md` "Economics" (cache reads 0.05x on Opus 5.5 and Sonnet 5.5).
5. **Exact-id matching.** A model id is priced only by the entry whose key equals it, or equals it once a trailing date
   suffix `-YYYYMMDD` is removed (`claude-opus-5-5-20260401` -> `claude-opus-5-5`). No other prefix match:
   `claude-opus-5-5` never takes `claude-opus-5`'s price. An id with no exact entry is unpriced and goes to
   `unpriced_models`. This holds for `scripts/coord_meter.py`; if `src/subagent/telemetry/cost.py` uses the same prefix
   rule, it changes the same way.
