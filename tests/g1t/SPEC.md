# G1t: one validated reader for cost numbers (coordinator countermeasure, 2026-11-27)

Cause: each module parses cost, credit and token numbers its own way, so every review round finds another
reader that lets NaN, inf, a bool, a negative value or an overflow through, or turns a bad value into 0.
Countermeasure: one reader and one checked sum, used by every cost-pipeline read, and a scan test that keeps
it that way.

## 1. `subagent.amounts` (new module, no imports from the rest of the package)

`read_amount(v) -> float | None` never raises. It returns a finite float that is 0 or more, or None
(unknown).
- None, a bool, and the strings "null", "unknown" or "" (ignoring case and surrounding spaces) give None.
- An int or float gives `float(v)` when that is finite and 0 or more. NaN, ±inf, a negative value, or an int
  too large for a float give None. -0.0 gives 0.0.
- A str is stripped and parsed with `float()`. The same rules apply, and a parse error gives None.
  `"1.5"` gives 1.5.
- Anything else (list, dict, Decimal, object) gives None.

`checked_sum(values) -> float | None` never raises.
- It returns None if any element is one `read_amount` rejects (None included).
- It returns None if the running or final total is not finite.
- Otherwise it returns the float sum. An empty iterable gives 0.0.
- Callers keep their own rule for an empty list. For example, `_cost_sum([])` stays None.

## 2. Every cost-pipeline read goes through these two

In scope: `src/subagent/report.py`, `src/subagent/telemetry/cost.py`, `bench/run.py`,
`src/subagent/loop/loop.py` `_cost_sum`, and `src/subagent/config.py` pricing.
- `report._num`, `bench.run._num` and `telemetry.cost._num` are removed or become thin wrappers over
  `read_amount`. `bench.run._num` keeps its signature: it returns the first name whose value is accepted.
- Every sum of costs, credits or tokens in those files uses `checked_sum`, or returns None on any unknown
  part. `_cost_sum` keeps every G1r and G1s rule.
- `cash_usd` from a run record is read through `read_amount`. A rejected `cash_usd` is unknown, never shown as
  a cost.
- **Tokens and credits.** A key that is absent, or None, counts as 0, as before; that is how usage is recorded.
  A value that is present but rejected (NaN, inf, a negative value, a bool, garbage) makes that total unknown.
  - The run's cost, if computed from it, is unknown.
  - A credits-priced provider with rejected credits is unknown, never $0.00.
  - A bench cell's token fields show None.
  - The `_num(...) or 0` pattern is gone from the in-scope files.
- The tiered and untiered pricing rules from G1q are unchanged.

## 3. Config prices are validated at load

- Every numeric value under `[providers.<n>.pricing]` is read through `read_amount` when the config loads,
  nested tables such as `api_equivalent` included.
- A value it rejects is reported in `Settings.warnings`. The warning names the provider, the dotted key and the
  value's repr. The value becomes None in the loaded `PricingSpec`, so every reader treats it as unknown.
- An explicit unknown ("null", "unknown", "") becomes None with no warning. pricing.toml uses `"null"` this way.
- A bad price never raises, and never stops the config loading.
- `monthly_usd_cap` follows the same rule.
- The package pricing table (`src/subagent/pricing.toml`, as loaded by `telemetry/cost.py`) is read the same
  way. A model with a rejected rate is unpriced, never priced at 0 or at another tier.

## 4. Scan test (in the style of safe_io's)

An AST scan over the in-scope files fails when:
- it finds a call to `float()` outside `subagent/amounts.py`;
- it finds a function defined there named `_num`, `_float` or `_to_float` that does not call `read_amount`;
- it finds an expression `X or 0` / `X or 0.0` where X reads a cost, credit or token value.

Rules for the scan:
- Uses that are not amounts (timestamps, wall seconds, percentiles of wall time) are allowed by an explicit
  allowlist of (file, function) entries in the test, each with a reason.
- An allowlist entry that no longer matches anything fails, so the list cannot go stale.
- The modules outside this package's scope are listed in the test as pending exceptions, each with a reason.
  They are not scanned. A test asserts that the list is exactly these four, so a new module cannot slip
  into it:
  - `runs.py`, `providers/` and `lane_status.py`: M-R's open security branches change them.
  - `graph/`: M-D's track.
