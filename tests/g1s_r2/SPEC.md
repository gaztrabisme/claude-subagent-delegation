# G1s round 2: the residuals the G1s reviews found (M-G, from the Fable and Opus G1s reviews, 2026-11-27)

1. `subagent.loop.loop._cost_sum` never raises, and never returns a sum that is not finite.
   - An int too large for a float (for example `10**400`) makes that field None.
   - A field whose sum overflows to inf (for example two entries of `1e308`) is None.
   - All the G1s and G1r rules are unchanged.
2. `subagent.report._num(v)` returns None for a bool (`True`, `False`) and for a value that is not finite.
   - Not finite means NaN, +inf or -inf, given as a float or as a string such as `"nan"`, `"inf"`,
     `"-Infinity"`.
   - It also returns None, without raising, for an int too large for a float.
   - Its other behaviour is unchanged:
     - None, "null", "unknown" and "" give None.
     - A finite numeric string such as `"1.5"` gives 1.5.
     - A finite int or float gives that float.
     - Anything else that `float()` rejects gives None.
3. `bench.run._num(mapping, *names)` skips a value that is not finite (NaN, ±inf) as it skips a non-number,
   and moves on to the next name. Its other behaviour is unchanged.
4. End to end, a recorded `cost_total` holding NaN, inf or a bool is unknown, never a number:
   - `report.price_delegations` falls back to the run costs as for a None; with no priced runs it gives None.
   - `bench.run.delegation_fields` gives `counterfactual_usd` None, and `worker_usd` None in the path with no
     config.
