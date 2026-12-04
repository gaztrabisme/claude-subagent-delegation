# gemini_usage round 2

Tests only, by a non-builder. Source: wiki/status/graph/REVIEW-gemini-usage-deepseek.md and REVIEW-gemini-usage-claude.md. Round 1
(tests/gemini_usage) is unchanged and must keep passing. File: test_gemini_usage_r2.py; offline (a recording runner, and
`subprocess.run` patched to capture kwargs; agy is never started).

1. A huge JSON integer for a fraction (400 digits, either sign) is a bad fraction: `parse_gemini_usage` returns None (today
   OverflowError), and `gemini_usage` returns None and does not cache it (the next call asks again).
2. Deeply nested runner output (`"[" * 100000`, `'{"a":' * 100000`, balanced brackets, nesting inside a SUCCESS object) gives None from
   `gemini_usage`, uncached (today RecursionError escapes).
3. `gemini_stop` never raises on a reading: huge, negative-huge, NaN, inf, string, None and missing values, non-string or unparsable reset
   times, an empty dict. It returns None or a closure dict (state "closed", reason str). The real low sample still closes until
   2026-12-08T11:37:52Z. (Today it raises OverflowError on a huge value.)
4. The real runner (`gemini_usage()` with no runner, `subprocess.run` patched) passes an explicit `env=` dict built from the child-env
   allowlist (see `Settings.base_child_env` in config.py: PATH, HOME, LANG, TERM, TMPDIR, LC_*, no name with KEY/TOKEN/SECRET/PASSWORD),
   never os.environ wholesale: `DEEPSEEK_API_KEY` and `ANTHROPIC_AUTH_TOKEN` set in the parent do not reach it, a variable outside the
   allowlist does not, and PATH does. The tests do not pin how the env is built (a Settings, or a small local allowlist).
5. The real runner calls `subprocess.run` with a list argv equal to the pinned agy argv, no shell, a timeout (0 < t <= 120), `stdin` set
   to `subprocess.DEVNULL`, and `start_new_session=True`. A `TimeoutExpired` gives None.

Fail at c3e7323 (16): the 4 parser and 2 reader huge-integer cases, the 4 nested-output cases, 2 stop-rule readings (huge values),
`test_the_real_runner_passes_an_explicit_env`, `test_a_provider_key_in_the_parent_does_not_reach_agy`,
`test_only_allowlisted_variables_reach_agy_and_path_does`, `test_the_real_runner_starts_its_own_session`. Pass today (11, pins that must
stay): the other 7 stop-rule readings and the real-sample closure, list argv with no shell, timeout with stdin DEVNULL, and timeout to None.
A throwaway minimal fix made all 95 tests (r1 and r2) pass.
