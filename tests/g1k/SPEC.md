# G1k: follow-up to G1i, the M0 fix and the T3 fix (S130, S128, S134)

Reader: the non-builder test writer and the builder. Each item is fail-closed (it can only count fewer passes or
more runs, or turn a crash into a clean refusal).

## A. Run caps (`src/subagent/lane_status.py`, G1i notes, S130)

1. A refused hop with no code appears in `refused_codes` as `null`; such a record counts toward the cap (pin it).
2. A run record whose `refused_codes` key is present but is not a list (null, a string, a number) counts toward the
   cap. A record with no `refused_codes` key at all keeps the S123 rule.

## B. Coordination meter (`scripts/coord_meter.py`, M0 notes, S128)

3. Under `<projects>/<sid>/subagents/`, an `agent-*.jsonl` entry that is a broken symlink, a directory, or anything other
   than a regular file is skipped with a warning naming it, never read. The run exits 0 and reports the other files.

## C. T3 builder counting (`src/subagent/report.py`, `src/subagent/loop/loop.py`, S134)

4. **(a) Allow-list.** A round entry passes only when its status is `done`, or when it has no status and is not a
   parallel worker entry. Any other status, including an unknown one or a non-string, does not pass. This replaces the
   deny-list.
5. **(b) Round-wide violations.** In a parallel round whose round status is `violated_tests`, or where any worker's
   entry has violations, no worker's entry passes.
6. **(c) Worked.** A run counts as worked, and so stays in `runs`, when it has any tool call (`tool_calls` > 0), any
   output token (`usage.output` > 0), or any turn (`turns` > 0). "Never worked" (S131 rule 1) requires all three to be 0.
7. **(d) Pre-S132 parallel rounds.** `loop._delegation_rounds` adds `status_source: "worker"` to each parallel worker's
   rounds[] entry (additive; nothing else in `loop/` changes). A parallel worker entry without
   `status_source: "worker"` (written before S132) cannot be judged: it counts as not passed, and is counted in
   `run_roles.builder.unjudgeable_pre_s132` (int; per provider when above 0). A delegation is parallel when more than
   one rounds[] entry in it shares a round index, or when its mode is `parallel` (use whichever the record carries).
8. A non-string status or finish_reason in a corrupt record does not crash the report. The entry does not pass.

Existing keys keep their meaning; new keys are additive.
