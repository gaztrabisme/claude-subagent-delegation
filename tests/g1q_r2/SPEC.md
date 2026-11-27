# G1q round 2: no aggregated path prices a tiered model at the cheap rate (both G1q reviews)

Reader: the non-builder test writer and the builder.

1. `src/subagent/telemetry/cost.py` `build_rows` (the cost join) and `src/subagent/report.py` `_run_row` price
   aggregated run tokens with `Pricing.usd_aggregate`, not the untiered `Pricing.usd`. When the aggregate prompt is above
   a tiered model's threshold, the counterfactual is `None` (unpriced), never the cheap rate. `report._run_row` must not
   overwrite a `None` counterfactual from `price_run` with a recomputed cheap value.
2. Wherever `report.py` and `cost.py` sum or show counterfactuals, an unpriced one stays unpriced: it is shown as
   "unpriced" (or `null` in JSON), never as `0.0`. A sum that includes an unpriced part is shown with that part named
   as unpriced, and never as a smaller complete number.
3. Nothing in `loop/` changes. `loop.py`'s own summing of counterfactuals is out of scope and is reported.
