# G1u: the three G1t findings that show a number where the value is unknown (M-G, 2026-11-27; S151)

## 1. Per-run worker credits in `src/subagent/loop/loop.py`

Every per-run `worker_credits` reads `run.usage.credits` through `amounts.read_amount` and rounds only after that read
(`round(value, 2)`). This covers the single-worker result, the parallel-work entry, the autopilot entry and the
review result.
- A run that reports no credits (None) behaves as today: the key is absent or None, and the run counts as no credits.
- A run whose credits value is rejected (NaN, inf, a negative value, a bool or garbage) gets `worker_credits` None
  and `"worker_credits_invalid": true` on that entry. This is an additive key, absent when nothing is rejected.
- Review: the existing rule stays (a rejected part makes the review's credits total None). The review result also
  carries `worker_credits_invalid: true` when that happens. A review total of exactly 0.0 keeps today's behaviour.

## 2. Credit aggregates in `loop.py`

Every aggregate built from `worker_credits` entries is None when any contributing entry carries
`worker_credits_invalid: true`. That covers the hand-back `worker_credits`, the `_parallel_work` total, the autopilot totals, and
`extras["credits"]` from the test writer, reviews and fixes. Entries with no credits still drop out, as today. Clean
inputs give the same output as fuse.

## 3. Duplicate message records in `scripts/coord_meter.py`

When one message (id and path) has several records:
- if any record has a rejected usage count, the message's usage is unknown, and its tokens, USD and every total that
  includes it are None, as in G1t round 2;
- if every record is clean, the record chosen stays the current one: the largest by size, then by output.

The output for clean transcripts is unchanged.

## 4. Verification step (P6)

The countermeasure is "one validated reader". Its verification has two parts:
- **(a)** `tests/g1u` adds a scan using `tests/g1t_r2/scanner.py`'s file list and amount words. Outside
  `subagent/amounts.py`, it flags any `round(` call whose argument text contains an amount word, unless the
  argument is a call to an `amounts` helper. It uses a per-line allowlist with reasons and a stale-entry check.
- **(b)** Each wave review counts the raw amount readers that reviews find in scanned files. The target is 0. If the
  next wave counts more than 0, the wave review proposes a type-based scan. Part (b) is recorded in the decisions
  file, not tested here.
