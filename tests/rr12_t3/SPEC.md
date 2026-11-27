# RR-12 T3 fix: how `subagent report --json` counts verified builder runs (S131)

Reader: the non-builder test writer and the builder. Findings: the Fable and Opus re-reviews of G1 (1b39433) and
G1c (51afeea) in `wiki/status/rr12/`. Rules set by the coordinator in S131. `run_roles.builder` in
`src/subagent/report.py`; the dashboard's t3 row reads it.

1. **Never worked.** A builder run that did no work is not a builder run: a run whose record has finish_reason
   `refused`, `auth`, `no_lane` or `backend_error` (or round status `backend_error`) and 0 turns. It is in neither
   `runs` nor `verified_passed`, and it is not credited to any provider. It is reported as `run_roles.builder.never_worked`
   (int), with the same count per provider in `by_provider[<name>].never_worked`.
2. **Violations.** A round whose status is `violated_tests`, or whose `violations` list is non-empty, is never a
   verified pass, whatever its test result.
3. **Parallel.** In a parallel round where the merged suite result is copied onto every worker's entry, a worker is
   a verified pass only if its own status is `done` and the suite passed.
4. **No result.** A round entry with no test result (and no run verdict to fall back on) counts as not passed in the
   headline: it is in `runs`, not in `verified_passed`. Beside the rate: `run_roles.builder.unresolved` (int), and
   `run_roles.builder.pass_rate_resolved` = verified_passed / (runs - unresolved), rounded to 3 places, null when there
   are no resolved runs. Unknowns never raise the headline `pass_rate`.
5. **Every entry (S132, replaces "final entry").** A run that appears in several round entries is a verified pass
   only when every one of its entries passes. A run that failed in an earlier entry and passed in a later one is not a
   verified pass; it is counted in `run_roles.builder.passed_after_retry` (int), and per provider in
   `by_provider[<name>].passed_after_retry` when above 0. A no-result entry among them makes the run unresolved (rule 4)
   unless another entry already failed.
6. **Worker status in the loop (S132).** `loop._delegation_rounds` writes each parallel worker's own status into its
   rounds[] entry instead of copying the round-level status. Nothing else in `loop/` changes. Rule 3 reads that entry
   status.

Existing keys keep their meaning: `runs`, `verified_passed`, `pass_rate`, `by_provider[<name>].runs` and
`.verified_passed`. New keys are additive. The G1d lift (a `verified_pass` delegation lifts its final round when the
round's own tests give no result) still applies, and runs before rule 4.
