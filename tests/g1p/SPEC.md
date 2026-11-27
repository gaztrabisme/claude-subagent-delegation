# G1p: Claude Fable 5.2 priced; the meter never reports a null total (coordinator)

Reader: the non-builder test writer and the builder.

1. **Price.** `src/subagent/pricing.toml` gains `[models.claude-fable-5-2]` with `input = 8.00`, `output = 40.00` and
   `cache_read_multiplier = 0.025`; cache writes use the file's existing multipliers (1.25 for 5 minutes, 2.0 for 1 hour).
   The entry carries a comment naming its source: the claude-api skill (bundled with Claude Code 2.1.331), its
   "Current Models" table (cached 2026-11-03: Claude Fable 5.2, $8.00 input, $40.00 output per MTok, cache reads $0.20)
   and `shared/prompt-caching.md` "Economics" (cache reads 0.025x on Fable 5.2; writes 1.25x for 5 minutes and 2x for
   1 hour). No other price changes.
2. **Never a null total.** In `scripts/coord_meter.py`, when one or more models in a role or in the total have no price,
   `usd` is the sum over the priced models, and a new field beside it, `unpriced_models`, lists the unpriced model ids
   (sorted). Example: `"usd": 12.34, "unpriced_models": ["claude-fable-5-2"]`. When every model is priced,
   `unpriced_models` is `[]`. The text or summary output, if the meter prints one, shows "<model> unpriced" beside the
   total. An unpriced model's tokens are still counted in the token totals.
   This changes the meaning of `usd` from "null when anything is unpriced" to "sum of the priced part". The locked M0
   tests that pin `usd` null for an unpriced model change through a fail-closed TCR that also asserts `unpriced_models`
   names the model. The total is never presented without its unpriced list.
3. **Dashboard.** `scripts/owner_dashboard.py`'s `spend` row: when the meter's `total.unpriced_models` is non-empty, the
   note says "<models> unpriced", so the figure is never read as complete.

## Round 2 (coordinator): exact-id pricing

4. **More prices, same source.** `[models.claude-opus-5-5]`: `input = 4.00`, `output = 20.00`, `cache_read_multiplier = 0.05`.
   `[models.claude-sonnet-5-5]`: `input = 2.00`, `output = 10.00`, `cache_read_multiplier = 0.05`. Source: the claude-api
   skill's "Current Models" table (Opus 5.5 $4 / $20, cache reads $0.20; Sonnet 5.5 $2 / $10, cache reads $0.10) and
   `shared/prompt-caching.md` "Economics" (cache reads 0.05x on Opus 5.5 and Sonnet 5.5).
5. **Exact-id matching.** A model id is priced only by the entry whose key equals it, or equals it once a trailing date
   suffix `-YYYYMMDD` is removed (`claude-opus-5-5-20260401` -> `claude-opus-5-5`). No other prefix match:
   `claude-opus-5-5` never takes `claude-opus-5`'s price. An id with no exact entry is unpriced and goes to
   `unpriced_models`. This holds for `scripts/coord_meter.py`; if `src/subagent/telemetry/cost.py` uses the same prefix
   rule, it changes the same way.
