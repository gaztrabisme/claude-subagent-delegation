# Graph admission: refused lanes stay closed (pins for S243 and CG-1)

Pin tests, written by a non-builder against code that already behaves this way. They change no behaviour.

`graph/worker.py:_lane_open_fn(settings)` builds the `lane_open(lane)` callback that `Admission` consults. It reads
`LaneStatusStore.snapshot`, which closes a lane at read time when `os_boundary_refusal(driver)` (RR-17, hook-guard drivers
off darwin) or `uncontained_refusal(driver)` (CG-1, `UNCONTAINED_REFUSED`) names a reason. Pinned here:

1. With `UNCONTAINED_REFUSED` at its production value, a codex lane and a grok lane are not open, even on darwin
   (so the CG-1 refusal alone closes them). Every test is marked `uncontained_refusal` so the conftest fixture leaves the
   production value in place.
2. A claude-driver lane in the same settings stays open on darwin.
3. `HOOK_GUARD_DRIVERS` is `{claude, codex, dsh}`, so with `sys.platform` set to "linux" the claude lane is not open (RR-17).
   The codex lane is also closed there (RR-17 comes first; CG-1 closes it either way).
4. Through a real `Admission` (SQLite store, injected clock, `lane_open=_lane_open_fn(settings)`), a request on the codex
   lane is never granted: it queues with reason `lane_closed` and, after `lane_closed_timeout_s`, is refused as
   `lane_closed_timeout`. A request on the open claude lane is granted. No Temporal server is needed: admission is
   plain SQLite, so this case is included.
