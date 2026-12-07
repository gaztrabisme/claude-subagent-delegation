# GW-USAGE: wire gemini_usage into the antigravity lane refresh (owner decision S249, 2026-12-07)

`gemini_usage`, `parse_gemini_usage` and `gemini_stop` already exist in `src/subagent/lane_status.py` (locked tests in
`tests/gemini_usage`, `tests/gemini_usage_r2`). Nothing calls them. This package wires them in. Tests only; the builder changes src.

## The one call site

**`probe_stale_lanes(settings, store, prompt_turn, ...)` in `src/subagent/lane_status.py`.** It is the only refresh path: the CLI
(`subagent lanes --probe`) and the MCP server's background probe both call it. `snapshot` stays read-only and must never run agy.

Builder instruction. At the start of `probe_stale_lanes`, BEFORE the first `store.snapshot(...)` (so the lane is already a closure
when `lanes_to_probe` decides what to prompt), do for the providers whose `cfg.driver == "antigravity"` (by driver, never by lane name):

1. Skip the step entirely when there is no antigravity provider: `gemini_usage` is not called at all for claude, dsh, codex or grok lanes.
2. `usage = gemini_usage()` (the module-level name, called with no arguments; the real reader with its own 300 s cache, so two
   antigravity lanes in one pass, or two passes within 300 s, run agy once). The step runs on every pass, whether or not the stored
   lane status is stale.
3. `stop = gemini_stop(usage)`. If it is not None, for each antigravity lane close it in `LaneState(settings.session_root)`:
   `.close(name, until, "gemini_quota", stop["reason"])`, where `until` is `stop["closed_until"]` parsed as an ISO-8601 datetime (`Z`
   accepted). Closing through `LaneState` is what makes `snapshot` report `state == "closed"`, `source == "closure"`, the reason and
   `closed_until`, makes `lanes_to_probe` skip the lane (no prompt probe), and makes dispatch skip it.
4. If `usage` is None (agy missing, timeout, unparsable) or `gemini_stop` returns None: change nothing. No closure is written, an
   existing closure (from this or any other cause) is left exactly as it is, and nothing raises. The refresh continues normally and
   still prompt-probes the open lanes. A healthy reading does not reopen a lane.
5. Nothing is called at import or server start; `snapshot`, `lanes --json` without `--probe`, and `list` never read the quota.

## What the tests expect (tests/gemini_usage_wire/test_gemini_usage_wire.py)

- Seam: `lane_status._run_agy_usage` is monkeypatched, so the real `gemini_usage`, parser, stop rule and cache run; agy never starts.
  Reset times in the fixtures are built from the real clock (weekly +2 h, 5h +1 h) so closures are live.
- Stop: weekly under 0.25 closes every antigravity lane until the weekly reset; 5h under 0.15 until the 5h reset; reason names the
  bucket; `LaneState.closed(lane)` is set; the closed lane is not prompt-probed; a freshly probed (non-stale) lane is closed too.
- No stop (healthy) and a None reading (runner error, timeout, non-JSON, non-SUCCESS status): lanes stay open, no `LaneState` entry,
  no crash, and the open lanes are still prompt-probed. An existing closure survives a None or healthy reading unchanged.
- Only antigravity: with no antigravity lane the reader is never called; a stop closes antigravity lanes and not the claude or dsh
  lanes; the check is by driver (a claude lane named "gemini" is not closed; an antigravity lane named "my-lane" is).
- Cache (300 s): two lanes in one pass run agy once; a second pass within 300 s runs it zero more times and a cached stop still
  re-closes a reopened lane; with the cache aged 301 s the next pass runs agy again.
- Nothing automatic: importing `subagent.lane_status`, `subagent.mcp_server`, `subagent.cli` runs no agy; `snapshot` makes no read.
- Dispatch: an antigravity lane closed by the refresh gets zero dispatches (`Registry._route` records one hop `skipped_closed`, the
  run fails, the agy binary never starts). `test_dispatch_skips_an_antigravity_lane_closed_in_lane_state` pins the existing
  mechanism and passes on the current code; the other tests fail on it because `probe_stale_lanes` never reads the quota.
