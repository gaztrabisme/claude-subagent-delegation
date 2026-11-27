# G1l: T3 detection and visibility follow-up (S138, citing S134)

Reader: the non-builder test writer and the builder. Every item is fail-closed.

1. **(a) Round index.** `loop._delegation_rounds` writes `round_index` (int, the round the entry belongs to, the same
   value for every worker of one parallel round) on every rounds[] entry it writes, sequential and parallel. Nothing else
   in `loop/` changes. If `tests/test_trace_schema.py` validates rounds[] entry keys, `round_index` is pinned there by a
   TCR; if it does not, the TCR adds a check that a delegation record's rounds[] entries, when written by the current
   loop, carry an int `round_index` (stricter, fail-closed).
   **Detection in `report.py`:** a delegation is parallel when its mode is `parallel`, or more than one entry shares a
   `round_index`. For old records with no `round_index` (written before G1l), a delegation in which more than one run
   carries the same `round` value is treated as parallel. Its entries without `status_source: "worker"` are unjudgeable
   (counted in `unjudgeable_pre_s132`).
2. **(b) Stamp only own status.** `status_source: "worker"` is written only on an entry whose worker's own status was
   found. An entry that falls back to the round status carries no `status_source` and counts as unjudgeable.
3. **(c) Always shown.** `run_roles.builder.unjudgeable_pre_s132` is always present (0 when none). Per provider it is
   present when above 0. The text report's builder line and the HTML report both show it. Locked tests that pin the
   exact builder key list change through a fail-closed TCR that adds the key.
4. **(d) Invalid usage.** Negative `turns` (or negative `tool_calls` or output) counts as worked, never as "never worked".
   A non-numeric `usage.output`, `usage.turns` or `tool_calls` makes that run unresolved (not passed, counted in
   `unresolved`), and never crashes the report.

Existing keys keep their meaning; new keys are additive.
