# GW-USAGE r2: stop readings only extend closures, never erase harness_unverified

Defect: `_close_gemini_quota_lanes` called `LaneState.close`, which overwrites any
existing entry. A stop with `closed_until` at or before now reopened a live closure,
a shorter stop shortened a longer one, and a `harness_unverified` entry (closed past
its time by design) lost its safety hold.

## Required behaviour

1. `LaneState.close_if_later(lane, until, code, message) -> bool`. The read, the
   compare and the write happen in one critical section under `_locked` (the lock
   `close` uses).
   - Returns False and writes nothing when: `until <= now`; the existing entry's code
     is `harness_unverified` (live or not); or the existing entry is still live
     (`closed_until` in the future) and its `closed_until >= until`.
   - Otherwise writes the entry `close` would write (same fields, `until` capped at
     MAX_CLOSE after now) and returns True.
   - An existing entry that has expired, with any code other than `harness_unverified`,
     may be replaced. A live entry with a shorter `closed_until` is extended.
2. `_close_gemini_quota_lanes` uses `close_if_later` and never calls `.close(`.
3. `tests/gemini_usage_wire` keeps passing unchanged.

## Tests (this folder)

- (a) a stop with `closed_until` in the past or at now leaves a live closure alone;
- (b) a shorter stop leaves a longer live closure alone; an equal one too;
- (c) a `harness_unverified` entry (future, shorter, or already past) is never replaced;
- each of (a)-(c) directly on `LaneState` and through `probe_stale_lanes` with a faked reader;
- a later stop extends a shorter live closure; an expired non-harness entry is replaced;
- no entry: written, True;
- concurrency: a `harness_unverified` close landing after the reader's read survives;
  the read and the write are inside `_locked`;
- static: `_close_gemini_quota_lanes` has no `.close(` call and uses `close_if_later`.
