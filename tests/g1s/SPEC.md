# G1s: the two G1r residuals (coordinator, 2026-11-27)

1. `subagent.loop.loop._cost_sum(costs)`: for each field (`provider_usd`, `counterfactual_usd`), a value
   that is not a number makes that field's sum None. It must never raise. Not a number means: anything other
   than an `int` or `float`, a `bool`, or a float that is not finite (NaN, +inf, -inf). Examples:
   `"1.5"`, `"abc"`, `[]`, `{}`, `True`, `float("nan")`, `float("inf")`.
   The field that is clean is still summed. Example: `[{"provider_usd": 1.0, "counterfactual_usd": "x"}]`
   gives provider 1.0 and counterfactual None.
   The G1r and G1r round-2 rules are unchanged: missing or None is unknown; an entry that is not a dict, or
   an empty list, makes both fields None; all-present numbers are summed; a real 0.0 stays 0.0; ints sum.
2. **The report.py path with a config** (`subagent.report.worker_usd(config_path, records)`, and
   `bench.run.delegation_fields` called with a `config_path`). A delegation record whose `cost_total` is the
   real output of `_cost_sum([None])` (both fields None) must not count as $0:
   - (a) If no run named by that delegation has a price, `worker_usd` returns None.
     Example: the provider has no pricing in the config, or the runs' cost is null.
   - (b) If the delegation's runs are priced by the config, the result is the sum of those run costs, a
     positive number, never 0.
   - (c) With two delegations, one priced and one unknown, the result is None, not the priced one's cost.
   - (d) `bench.run.delegation_fields` with that `config_path` gives `worker_usd` None in case (a) and
     `counterfactual_usd` None.
   Configs are TOML files in `tmp_path` loaded through the real `config_load(extra=...)`. No network, and no
   real keys.
