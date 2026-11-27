# G1u round 2 (M-G, from the Fable and Opus G1u reviews, 2026-11-27)

tests/g1u/SPEC.md still holds. This round adds:

1. **B1.** Code that reads `extras` must work when the `credits_invalid` key is absent, as with a stubbed
   `_prepare_tests` that returns extras without it. Absent counts as "not invalid".
   `tests/test_review_b1.py::test_review_b1_autopilot_goal_uses_verification_budget` must pass.
2. **B2.** When any task entry of `_parallel_work`'s result carries `worker_credits_invalid: true`, the result itself
   carries `worker_credits_invalid: true` at top level, and its `worker_credits` is None.
   - Autopilot, with `parallel` set, treats such a round as invalid: its final `worker_credits` is None.
   - Its hand-back totals are None in the same way.
   - A clean parallel run gives the same totals as fuse.
3. **Log line.** The `_parallel_work` end-of-run "AI credits" line never prints a number when the total is unknown.
   It prints "unknown" instead.
4. **Round summary.** A round whose credits were rejected shows `credits_invalid: true` in the autopilot result's
   round summary (`_round_brief`), so a reader can tell it from "no credits reported". The key is absent otherwise.
