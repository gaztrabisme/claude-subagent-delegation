# G1q: Claude Haiku 5.5 priced, with its two prompt-size tiers (coordinator)

Reader: the non-builder test writer and the builder.

Source: the claude-api skill bundled with Claude Code 2.1.331.
- Its "Current Models" table (cached 2026-11-03) gives Claude Haiku 5.5 $0.10 input and $0.50 output per MTok, and
  notes "Prices above are for prompts up to 100K tokens ($0.50 / $2.50 beyond)".
- `shared/models.md` says the same: "$0.10 / $0.50 per MTok when the prompt is 100K tokens or fewer and $0.50 / $2.50
  above that".
- `shared/prompt-caching.md` § Economics names no special cache-read rate for Haiku 5.5. The file's default
  multipliers therefore apply: reads 0.1x, writes 1.25x for 5 minutes and 2x for 1 hour.

1. `src/subagent/pricing.toml` gains `[models.claude-haiku-5-5]` with `input = 0.10` and `output = 0.50`, plus a
   long-prompt tier: `long_prompt_threshold = 100000`, `long_input = 0.50`, `long_output = 2.50`. It has a source
   comment in the style of the other entries. No other price changes.
2. `scripts/coord_meter.py` prices each message of a tiered model by its own prompt size. The prompt is the message's
   input plus cache read plus cache write tokens. Above the threshold, the whole message (input, output and cache
   tokens) is priced at the long rates, with the cache multipliers applied to `long_input`. At or below it, the normal
   rates apply. A model without a tier is priced as before. Exact-id matching (G1p) still holds.
3. If `src/subagent/telemetry/cost.py` prices `claude-haiku-5-5`, it uses the same tiers per run record, or, if it only
   sees aggregated tokens, marks the cost as unpriced for runs whose prompt size it cannot tell (never the cheap rate).
