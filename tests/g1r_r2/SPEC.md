# G1r round 2: a worker block with no cost at all is unknown, not $0 (Fable's G1r review, B1)

Reader: the non-builder test writer and the builder.

`loop._cost_sum(costs)` skips entries that are not dicts, so a block whose whole `cost` is None counts as $0. Such a
block is real: `run.cost` is None when pricing raises, or when a native-usage driver returns no cost.

1. An entry that is not a dict (None or anything else) makes both `counterfactual_usd` and `provider_usd` None.
2. An empty list gives None for both, because no cost is known.
3. Every entry a dict with both values present: as today, and a real 0.0 stays 0.0.
4. Downstream, a delegation record whose `cost_total` came from such a sum carries None, and `bench/run.py
   delegation_fields` reports None for it, never 0.0.

Only `_cost_sum` changes in `loop/`.
