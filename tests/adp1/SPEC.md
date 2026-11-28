# ADP-1 and PMD-54: acceptance tests

Written by a non-builder. Locked by `gates/adp1.LOCK.txt`; the builder does not edit them.
Diagnosis: `wiki/briefs-2026-11-28/adp1/diagnosis.md`.

## ADP-1 (PMD-53): relays are released only by their holders

Required behaviour:
1. A registry's shutdown ends only the adapter relays that registry took.
2. A registry that never took a relay (a lane probe, `doctor --prompt`) closes none.
3. Two holders of the same `(adapter, upstream)` share one relay. It stays up until the last
   holder releases it, in either order, and is closed after that.
4. A run started after a neighbour's shutdown gets a working relay.

Not specified: how it is done (reference counts, per-registry relays, an owner token). Tests use
only `Registry`, `create_agent`, `delegate`, `Registry.shutdown` and an HTTP GET through the
relay URL the child received in `ANTHROPIC_BASE_URL`.

Files: `test_adp1_relays.py` (5 tests, red on base), `test_adp1_guards.py` (2 tests, green on base:
a lone registry still closes its own relay; two agents of one registry share a relay).

## PMD-54: a silent upstream stops the run as idle

Required behaviour: a WORKING run whose child has produced nothing, and whose upstream has sent
no byte, for `idle_timeout` seconds is stopped with a reason naming idleness, well before
`run_timeout`. Same through the `strip_sampling` relay and direct to the upstream.
A run that is still emitting events, or still receiving bytes through the relay, is not stopped.

Not specified: which clock (child events, relay bytes, or both), and where the watchdog lives.
Note for the builder: the oMLX lane has shown a first token 1166 s after the request (run
`run-54bdab3e7ba6`, turn 37), so a 900 s silence rule can stop a legitimate long prefill.
That is a design choice for the owner; the tests use 1 s and say nothing about 900 s.

Files: `test_pmd54_idle.py`: 3 red tests (two parametrised cases, one on the stop reason),
2 green guards (events keep coming; a reply that drips bytes for longer than `idle_timeout`).

## Red and green on base (fuse 36d684a)

8 red, 4 green (the green ones are named `guard`). Run `gates/adp1.sh`; on base it fails by
design.
