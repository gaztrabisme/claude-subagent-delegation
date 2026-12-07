# H11-PROD round 2: redaction surfaces

Follows `tests/h11_prod/` (locked, untouched). Review `wiki/status/h11-prod/REVIEW-H11PROD-qwen4.md` found that
01e435e redacts `final_response` but not every other place a child's text lands. Same method as round 1, offline,
claude and dsh, no src change.

Every test: (1) the child emits the provider key (claude: the stand-in process records what it emitted; dsh: the
recording fake `dsh` replays a fixture holding it, and files it must write are written by the fake binary);
(2) the child ran and the key was in what it emitted; (3) the key, and its first 12 characters (so a clipped
fragment cannot pass), are absent from each surface; (4) a "[REDACTED]" marker is present where the text is
expected, so the text was replaced and not lost.

Surfaces read: `TaskOutcome` as journaled (`as_dict`), `run.transcript`, `run.summary()` (`last_activity`),
`run.detail()`, the MCP `transcript` tool with `raw=True`, and the MCP progress message (`mcp_server._report`).

- Distillation: a final text over the 7000-character default cap makes the dispatcher's default `distill=True`
  run a second child turn whose raw result replaced the redacted `result_text`. Asserts at least two child runs,
  `run.distilled`, and that the distilled text reached the outcome (claude), then the surfaces are clean.
- Transcript notes: an intermediate assistant message quoting the key (`_live_note` and `_ingest`), the tail
  shown by `last_activity`/progress, and, claude only, an in-flight snapshot taken while the child is still
  running. A key straddling the 240-character clip must leave no fragment (redaction before clipping).
- Child-written files: `.subagent/result.json` and `.subagent/test_change_request.md` holding the key reach
  `TaskOutcome.result_json` and `.test_change_request` (asserted present, so the check is not vacuous) and must be
  redacted in what the journal stores.
- Literal key (`test_literal_key.py`): `api_key = "..."` with no environment variable. Positive: a child was
  spawned, its `ANTHROPIC_AUTH_TOKEN` equals the literal, it emitted the literal in two messages. Negative: the
  text arrived (`echo ... done`) with the literal replaced by "[REDACTED]", and the outcome and trace are clean.

Expected on 01e435e: all but the literal-key test fail (distillation, transcript, files). Checked against a
scratch copy of `src` patched with the three reviewer fixes: all 12 new tests and all 52 of `tests/h11_prod` pass.
