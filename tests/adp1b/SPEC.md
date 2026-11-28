# ADP-1b: a run ends at its deadline, not at the reaper's convenience

Written by a non-builder, after the ADP-1 / PMD-54 package. Locked by `gates/adp1b.LOCK.txt`.
Diagnosis: `wiki/briefs-2026-11-28/adp1/diagnosis.md`, section "The 1102 s overrun".

Required behaviour: with the default `idle_timeout` (900 s) and a short `run_timeout` (2 s), a run
whose child hangs ends within `run_timeout` + 5 s:
1. the child is blocked on a request the upstream never answers, through the `strip_sampling`
   relay and direct to the upstream;
2. the child ignores `kill()`; the run is finished from the server side within `end_run`'s 2 s
   window plus the same 5 s.

Not specified: how. The cause is that the reaper wakes every `min(30, idle_timeout / 4)` s, so
the deadline is enforced on that cadence. A fix may decouple the cadence from `idle_timeout`, add
a deadline timer per run, or both.

Real overruns on the owner's machine also come from Mac sleep (wall-clock deadline passes while
the process is suspended); that is not testable here and not part of this package.

Files: `test_run_deadline.py`: 3 red (two parametrised, one stubborn child), 1 green guard
(a run that finishes inside its limit still completes).
Base (fuse 36d684a): 3 red, 1 green.
