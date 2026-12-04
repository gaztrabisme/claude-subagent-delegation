# doctor skips refused lanes

Defect: `_doctor_row` in src/subagent/cli.py sets available=False and the RR-17 reason for a driver `os_boundary_refusal` refuses, then
still runs `health_check(cfg)` and the prompt probe. Required: for a refused driver, no health check and no prompt probe; the row keeps
available False and the reason and carries `health == "skipped: refused"` (so the text table, which prints `row["health"]` when
`health_ok` is falsy, shows it); `health_ok` is not True; no prompt result. Other lanes are probed exactly as before.

Exit code, pinned as it is today (`hard` is set by a missing binary, a failed health check or a failed prompt, when probing; being
refused is not itself a failure): a refused lane whose binary is present exits 0 (probing, with `--prompt`, and `--no-probe`); a refused
lane with a missing binary exits 1 when probing; an open lane whose health check fails exits 1. Do not change this. (A refused lane whose
health check would have failed used to exit 1; it is not probed now, so it no longer does. That follows from the required behaviour.)

Tests (test_doctor_refused.py, offline; sys.platform is patched, `cli.health_check` and `cli._prompt_turn` are recorded stubs):
- new, fail today: no health check; no prompt probe (`--prompt`); JSON row (available False, RR-17 reason with the platform, health
  "skipped: refused", health_ok not True, no prompt); text table shows "skipped: refused" and stderr still carries RR-17; an open lane
  (grok) beside a refused one is probed and the refused one is not; linux and win32.
- regression pins, pass today: exit codes above; `--no-probe` exits 0; an open lane's failing health check exits 1; on darwin the same
  claude lane is probed.

Conflicts with existing locked tests: none. tests/r1e (RE3) and tests/r1b (B5.4) call doctor with `--no-probe` only, and nothing under
tests/ pins the health or prompt output of a refused lane.
