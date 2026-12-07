# COST-OFFPEAK: DeepSeek off-peak multiplier in price_run

Source: `wiki/status/cost-reconcile-2026-12.md`. The trace prices every DeepSeek run at the
flat peak rate; DeepSeek bills off-peak at half. Tests are offline.

## Contract

1. A provider's `[providers.<n>.pricing]` table (kind `per_token`) may carry
   `offpeak_multiplier`, a number greater than 0 and finite. Absent means no change
   (price exactly as today, for every provider that does not set it, including every
   provider in `examples/` that does not carry the key).
2. Peak window (built in, UTC, applies whenever the key is present): Monday to Friday,
   hours `[01:00, 04:00)` and `[06:00, 10:00)`. Everything else is off-peak: all other
   weekday hours, and all of Saturday and Sunday. Boundaries are exact: 01:00:00 is peak,
   00:59:59 is off-peak; 04:00:00 is off-peak, 03:59:59 is peak; 06:00:00 is peak,
   05:59:59 off-peak; 10:00:00 is off-peak, 09:59:59 is peak. The weekday is the UTC
   weekday of the timestamp.
3. Deciding timestamp: the run END time, the `ts` argument of `price_run` (the agent passes
   `run.finished_at`; the trace run record's `ts` is written at the same moment). The
   trace records no per-step times, so a run spanning a window edge is priced wholly by
   its end (the note's 2.3% residual). No split.
4. `price_run` multiplies `provider_usd` of a `per_token` run by the multiplier when the end
   falls off-peak; peak keeps the full price. `counterfactual_usd` is never changed. The
   other kinds (`local`, `flat_plan`, `credits`) ignore the key.
5. When the key is present and no `offpeak_hours_utc` is given, `note` is `"peak"` or
   `"offpeak"` by the same window. Without the key the note is unchanged from today.
6. Null stays null: an unknown or rejected token count, a missing rate, or a multiplier
   that is present but invalid (`None`, 0, negative, non-finite, a bool, a string) makes
   `provider_usd` `None` (never 0, never the unmultiplied price).
7. The report (`report.build`) and `provider_costs` price a run record that carries no
   run-end `cost.provider_usd` with the same rule, using the record's `ts`. A recorded
   run-end `cost.provider_usd` is kept as is (not multiplied again).
8. The month spend that `lane_status` reads (the envelope's `month_usd`) is the sum of the
   recorded run-end prices, so it follows the corrected price.
9. Trace schema stays 3; `price_run`'s result keeps its four keys (additive changes only).
