# G1r: an unpriced run makes a counterfactual sum unpriced, never $0; "0.00" restored (coordinator)

Reader: the non-builder test writer and the builder. All items are fail-closed.

1. `src/subagent/loop/loop.py` `_cost_sum`: when any cost has `counterfactual_usd` missing or None, the summed
   `counterfactual_usd` is None. Today it sums with `or 0`. With every value present, the sum is as before. Nothing else
   in `loop/` changes.
2. `bench/run.py` (around line 361): the per-cell counterfactual sum is None when any record's
   `cost_total.counterfactual_usd` is missing or None, and the bench CSV/summary writes it as empty or "unpriced",
   never 0. The provider-usd fallback a few lines below (`sum(... or 0)`, then `None` when the total is 0) follows the
   same rule: any record with a None provider_usd makes the fallback total None, and a real total of 0.0 stays 0.0.
3. Display: `src/subagent/telemetry/cost.py` `_fmt` prints an exact zero as "0.00" again, as before G1q round 2.
   The locked test `tests/g1q_r2/test_g1q_r2.py::test_cost_table_shows_unpriced_not_zero_or_partial_sum` changes through a
   fail-closed TCR. Its ban on "0.00" is narrowed from the whole lane line to the two counterfactual cells (`cf_usd`,
   `net_excl_prov`), which must read "unpriced". Every other assertion is kept.
