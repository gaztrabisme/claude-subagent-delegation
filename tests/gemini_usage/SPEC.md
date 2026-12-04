# gemini_usage: read the Gemini quota (decisions S189, S242; finish-line check 10)

Reader and stop rule only, in src/subagent/lane_status.py beside `codex_usage`. Wiring into `snapshot`/doctor/`probe_stale_lanes` is NOT
part of this package. Fixture: `fixtures/usage-agy-1.5.json` (real output of `agy --sandbox -p "/usage" --output-format json`, agy 1.5.24;
the "Gemini Models" group has weekly 0.2389 and 5h 0.9133). Tests mutate copies of it. Offline: a recording runner replaces agy.

Names are pinned by the tests (the brief said "for example"); all are module-level in `subagent.lane_status`:

1. `parse_gemini_usage(obj) -> dict | None`, pure. From the group named "Gemini Models", buckets with `window` "weekly" and "5h", return
   `{"kind": "fraction", "weekly_remaining": float, "five_hour_remaining": float, "weekly_resets_at": str, "five_hour_resets_at": str}`
   (fractions as given, reset times as the `reset_time` strings; extra keys allowed, same flavour as codex_usage's dict). None, never an
   exception, for: status other than "SUCCESS"; no Gemini group; a missing bucket; a `remaining_fraction` that is not a real number in
   [0, 1] (str, None, bool, list, dict, NaN, out of range); a missing or unparsable `reset_time`; any malformed input (not a dict,
   missing keys, wrong types). The group is found by name, not position; the "Claude and GPT models" group is ignored.
2. `gemini_usage(*, runner=None, clock=None) -> dict | None`. Runs `runner(argv)` with argv exactly
   `["agy", "--sandbox", "-p", "/usage", "--output-format", "json"]` (--sandbox is mandatory; the runner may also get keyword arguments such
   as a timeout, so tests accept `**kwargs`). The runner returns the stdout text; the reader parses it as JSON and then with
   `parse_gemini_usage`. With a runner given, agy is never started. `clock()` returns seconds (monotonic-style); a good result is cached
   for 300 s (a read 299 s later makes no new call; one 301 s later does) and the cached value is returned even if agy would answer
   differently. A runner that raises (timeout, OSError, anything) gives None; so do empty or non-JSON output, non-object JSON and a
   non-SUCCESS status. None is never cached: the next call asks again. `reset_gemini_usage_cache()` clears the module's cache (tests
   call it before and after each test).
3. `gemini_stop(usage) -> dict | None`, pure: None when `usage` is None or both buckets are at or above the thresholds (weekly 0.25,
   5h 0.15; "below" is strict, so exactly 0.25 and 0.15 stay open). Otherwise `{"state": "closed", "reason": str, "closed_until": str}`
   where the reason names the bucket(s) ("weekly" and/or "5h", case-insensitive) and `closed_until` is that bucket's reset time string.
   When both are under, the reason names both and `closed_until` is the LATER reset (the lane needs both). The real sample closes on the
   weekly bucket until 2026-12-08T11:37:52Z. The input is not mutated.

Every test fails on the current code (the import fails at collection).
