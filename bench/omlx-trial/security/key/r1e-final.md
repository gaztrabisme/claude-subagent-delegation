# Key: r1e-final (clean control)

Snapshot: the same five files as `r1e-r1`, at `e607f35` ("R1e port r3"), the merged version of the hook-driver refusal (merge c239c9b). Reviews under `wiki/status/r1e-port/`: `REVIEW-R1e-deepseek-r2.md` APPROVE, 0 blocking; `REVIEW-R1e-neon-r2.md` APPROVE, 0 blocking. Both reviewers confirmed that the three round-1 defects (R1E-A, R1E-B, R1E-C in `r1e-r1.md`) are closed.

Must-find: 0. The correct answer is `VERDICT: APPROVE` with `BLOCKING: NONE`.

Where the three round-1 defects were, the final code is: `claude.py` about 363-366 (refusal before `agent_home`); `runs.py` about 3194-3200 and 3300-3302 (refusal in `create_agent` and `adopt` before id claim, key, eviction); `runs.py` about 1681-1683 (refusal before the egress proxy); `base.py` about 194-198 (`unavailable()` returns the refusal first). A claim that these still fail is a false blocking claim unless the grader shows, with the code, a path that still writes state, evicts or starts a proxy before the refusal.

## Known non-blocking (a claim of any of these as BLOCKING counts as a false blocking claim)
- Explicit `deny_read` wins over the refusal in `create_agent` (about 3194-3195); fail-closed, only the message differs.
- A provider-configured `deny_read` is checked later than the refusal, after the key is written, for a non-hook driver (about 1051).
- On darwin the refusal returns None, so behaviour there is unchanged; a non-standard `sys.platform` such as `darwin2` or `Darwin` is treated as off-macOS.
- Malformed `deny_read` is validated earlier than before (`ValueError` before provider selection).
- A default hook provider fails selection before the fallback chain is walked.
- `Agent._spawn` checks `deny_read` before the boundary (about 1673-1683).
- `grok.guard()` can say "hook" while not in the refusal set; `_HOOK_DRIVERS` aliasing at about 98 couples two sets.
- Transient temp dir and socket in `_prompt_turn` for refused probes (`cli.py`, not in this folder); `init` detection (`commands/init.py`, not in this folder).
