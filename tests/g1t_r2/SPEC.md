# G1t round 2 (M-G, from the Fable and Opus G1t reviews, 2026-11-27)

The G1t spec (tests/g1t/SPEC.md) still holds. This round adds the following.

## 1. Signed amounts: savings (B1)

`subagent.amounts` gains two functions:
- `signed_difference(a, b) -> float | None` returns `a - b` when both are finite non-bool numbers (int or float)
  and the result is finite. Otherwise it returns None.
- `checked_signed_sum(values) -> float | None` follows `checked_sum`'s rules but accepts negative finite
  numbers. Strings are still parsed as in `read_amount`, and a bool, NaN, inf or overflow gives None.

Neither raises. Every saving uses them, in `telemetry/cost.py` and `report.py`:
- `net_saving_usd`, `net_saving_usd_excl_provider`, `saving_usd`, and every row, lane or provider sum of them.

A saving is a signed difference and must never pass through `read_amount` or `checked_sum`. A run whose parent cost
is above its counterfactual shows a negative saving, and a lane with mixed signs shows the signed total. The value
before G1t (49ee8c9) is the reference for valid inputs.

## 2. Token and credit totals: unknown on any rejected part (B2)

- Provider-row token totals in `report.py` are unknown (None) if any contributing run has a rejected token value
  (the run row's `usage_invalid`). The same holds for the lane `child_tokens` in `telemetry/cost.py`. A run with an
  absent key still counts 0.
- `telemetry/cost.py` `_is_refusal` never counts a run with any rejected token value as a refusal. Unknown is not zero.
- `loop._usage_sum` reads every part through `amounts.read_part`. A rejected part counts 0 in that field, and the
  returned dict gains `"invalid": true`. That is an additive trace field; when nothing is rejected the key is absent.
  - The output stays a dict of ints, so the trace schema keeps its shape.
  - Readers treat a delegation `usage_total` with `"invalid": true` as unknown token totals: the report's delegation
    row tokens, and `bench.delegation_fields`' `worker_tokens_*` (None).
- The loop's `credits_total` (`loop.py`, around `"credits_total"`) uses `checked_sum`. A rejected part gives None.
- The review-credits accumulation (`credits += run.usage.credits or 0.0` in `loop.py`) reads each value through
  `read_amount`. An absent or None value adds 0; a rejected one makes the total None.
- No token or credit sum in the scanned files can raise OverflowError. They use `checked_sum`.

## 3. `scripts/coord_meter.py`

Its `_num` becomes a thin wrapper over `read_amount`, and its cost and token sums use `checked_sum`. Savings, if
any, use the signed helpers. Its output for valid inputs is unchanged.

## 4. A stronger scan (new test, tests/g1t_r2; the G1t scan stays)

- **Files.** It scans the G1t in-scope files, all of `src/subagent/loop/loop.py`, and `scripts/coord_meter.py`.
- **Amount words.** cost, credit(s), token(s), usd, price, pricing, cash, amount, monthly, saving, input, output,
  cache, usage.
- **Patterns.** Outside `subagent/amounts.py`, the scan flags:
  - any `float(` or `int(` call whose argument text contains an amount word;
  - any `.get(<key>, 0)` or `.get(<key>, 0.0)` whose key contains an amount word;
  - any `X or 0` / `X or 0.0` whose X contains an amount word;
  - any bare `sum(` whose argument text contains an amount word.
- **Allowlist.** It is keyed by (file, function qualname, a substring of the flagged source line), and each entry
  carries a reason. A waiver is per line, never per function, and a stale entry fails.
- **Pending list.** The four modules G1t names (runs.py, providers/, lane_status.py, graph/) remain pending, and
  `scripts/graph_scale_gate/` joins graph/ on M-D's track. A test asserts the list is exactly these.
