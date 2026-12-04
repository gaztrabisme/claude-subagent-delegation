# PIN-1 round 5 (REVIEW-PIN1-deepseek-r3, blocking 1 and 2)

Contract for `scripts/mcp_launcher.sh`, run with `sh`, on top of round 4:

1. An env file that sets `IFS` (to `_`, `:`, a space, or the empty string) cannot defeat the scrub. The launch either
   succeeds with none of the targets (`LD_PRELOAD`, `DYLD_INSERT_LIBRARIES`, `PYTHONPATH`, `__PYVENV_LAUNCHER__`) in the
   environment of the validator python or the pinned python, or it refuses: exit 78, one stderr line starting
   `subagent-mcp launcher: refused:`, nothing on stdout, and neither python nor the entry point ran.
2. A target the shell cannot unset makes the launcher refuse. An env file with `readonly <TARGET>=/x`, or with
   `export <TARGET>=/x` and `readonly <TARGET>` on separate lines, gives exit 78 with a `refused:` line, and the
   validator python, the pinned python and the entry point never run. The launcher never exits 0 with a target present.
3. Regression: a normal env file plus caller-set targets still succeeds (exit 0), arguments arrive intact,
   `SUBAGENT_SERVED_COMMIT` is set, and no target is in either python's environment.
4. Observation: the validator wrapper replaces the single line `PY=/usr/bin/python3` in a copy of the launcher. Two
   recorders are used: `/bin/sh` stubs (they see `__PYVENV_LAUNCHER__`, which CPython consumes) and Python stubs under
   `#!<python> -I` (macOS strips `DYLD_*` from `/bin/sh`'s environment, so only these can see it). Tests copy every env
   dict and isolate HOME under the test folder.
