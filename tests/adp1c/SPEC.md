# ADP-1 round 2: the working-run silence watchdog (Fable review B1, B2, R4)

Written by a non-builder against build 4626d89. Locked by `gates/adp1c.LOCK.txt`.
`idle_timeout` is 1 s (3 s in the sleep test) and the reaper runs. Offline, in-process children.
The tests fix outcomes, not the mechanism.

## B1: silence counts only while a child is running (`test_watchdog_phases.py`)
- A child that has ended, then a verification that takes 3 s: a passing one ends COMPLETED, a
  failing one keeps its real verdict (not completed). Neither is `run_idle`.
- Silence before a spawn does not count: a 3 s rate-limit backoff between two children.
- `last_activity` is stamped at spawn: the retry child, 0.3 s after its spawn and before its own
  first event, sees an agent clock newer than `idle_timeout`; and a retry child that needs 0.6 s
  for its first event is not charged for the backoff.
- Not covered (no hook to slow them without editing src): goal evaluation, distilling, boot,
  health check, cold-load warm. The verification case exercises the same "no child" phase rule.
  The slow verification is a patched `runs.run_verification`.

## B2: the codex driver (`test_codex_watchdog.py`, real `Translator`)
- A codex command (`item.started`, 2.6 s silence, `item.completed`) and a reasoning item of the
  same shape end COMPLETED, not `run_idle`. Either the driver declares it does not bracket tool
  calls and the watchdog is skipped, or tool start and result are bracketed by item id.
- A codex run that hangs after one completed command is bounded: it ends within `run_timeout`
  (6 s) plus 5 s, not completed. Either design passes.
- An id-less `tool_use` never sticks in `tools_inflight`: on the claude driver, `tool_use` with
  no id then a hung child is stopped (by the idle rule) long before `run_timeout`.
- Guard: a quick codex run still completes.

## R4: a host sleep is not silence
Wall-clock `time.time` jumps 100 s while `time.monotonic` does not; with `idle_timeout` 3 s a
working run with no open tool must still be alive about 2 s later. The watchdog must use a
monotonic clock.

## Counts on 4626d89
Base: 9 red, 2 green (11 tests). After a correct fix all 11 are green. The 2 green are the
codex hang bound and the quick-codex guard; they also hold on base and stop a fix from over-reaching.
