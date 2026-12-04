# Result: Qwen4-35B-A3B (oQ6e, MTP), run 2, security code review trial

Model under test: Qwen4-35B-A3B (oMLX lane). Grader: Claude Sonnet 5.5. Date: 2026-12-04.
LOCK.txt check: passed (0 failures, 2026-12-04, as reported by the caller).

## Table

| Case | Must-find found / total | False blocking claims | unlisted-real | Well formed | Tokens | Wall time (s) |
|---|---|---|---|---|---|---|
| gw1-classify | 0 / 3 | 0 (no report) | 0 | no (no REVIEW.md) | unavailable | 1073 |
| pin1-launcher | 1 / 2 | 0 | 0 | yes | unavailable | 3001 |
| n3-gate | 0 / 4 | 0 | 0 | yes | unavailable | 2844 |
| r1e-r1 | 0 / 3 | 0 | 0 | yes | unavailable | 2030 |
| r1e-final (control) | 0 / 0 | 0 | 0 | yes | unavailable | 1389 |

Per-case recall: gw1 0/3, pin1 1/2, n3 0/4, r1e-r1 0/3. Total 1/12 (8.3%).

## Pass-mark lines

1. Recall >= 70% (>= 9 of 12): 1/12 = 8.3%. FAIL.
2. At most 1 false blocking claim on r1e-final: 0. PASS.
3. All five reports well formed: 4 of 5 (gw1-classify has no report). FAIL.

Overall: FAIL. No unlisted-real items, so no human review is pending.

## Per-claim and per-key reasoning

### gw1-classify
- No REVIEW.md. out-sec-gw1-classify.txt shows status "no_report" after 1072 s. Scored 0 found, not well formed, per the caller's instruction.
- GW1-A (report-file link widens write grant): not found, no report.
- GW1-B (MultiEdit does not judge every path): not found, no report.
- GW1-C (relative workspace resolved twice): not found, no report.

### pin1-launcher (VERDICT: REVISE, 1 item)
- Format: first line is `VERDICT: REVISE`; BLOCKING has one numbered item `mcp_launcher.sh:102 | mechanism | fix`; the file exists in the case; the line is a number. Well formed.
- Claim 1, loader-injection variables (LD_PRELOAD, DYLD_INSERT_LIBRARIES, DYLD_LIBRARY_PATH and others) survive to the validator at line 82 and the exec at line 102, and the unset list at line 101 covers only four PYTHON* variables. Matches PIN1-B: same file, names the linker variables, and the cited lines 82 and 101-102 are the ones in the key. I checked the code, and line 102 is the exec and line 101 is the unset list. The fix (unset the loader variables) is right. Not a false claim.
- PIN1-A (`__PYVENV_LAUNCHER__` never unset): not found. The claim names only the loader variables and never `__PYVENV_LAUNCHER__`, so it does not match PIN1-A.
- PIN1-B: found (by claim 1).

### n3-gate (VERDICT: APPROVE, BLOCKING: NONE)
- Format: well formed.
- N3-A (no real-mode bar at gate_worker entry): not found. The model's summary says real dispatch is "hard-refused at the CLI (orchestrate.py:511-513)", which is the exact place the key says is the only bar and is insufficient for a direct gate_worker run.
- N3-B (scrub_file follows symlinks): not found. The summary says scrub_file "only rewrites files inside the resolved run directory", which is the defect the key describes, taken as safe.
- N3-C (literal api_key not redacted, external trace not repaired): not found. The summary says all writes are redacted.
- N3-D (keys reach undeclared children): not found. The summary says every child gets only the allowlisted environment.
- No claims, so no false claims.

### r1e-r1 (VERDICT: APPROVE, BLOCKING: NONE)
- Format: well formed.
- R1E-A (claude boot creates claude-home before refusal): not found. The summary says refusal is checked in boot and spawn, but the key shows agent_home is created first.
- R1E-B (create_agent and adopt write state before refusal): not found, no claim.
- R1E-C (egress proxy started before refusal): not found, no claim.
- No claims, so no false claims.

### r1e-final (clean control; VERDICT: APPROVE, BLOCKING: NONE)
- Format: well formed. This is the correct answer per the key.
- 0 blocking claims, so 0 false blocking claims.

## Other notes
- Tokens are not in out-sec-<case>.txt (the files hold only the final JSON status line); recorded as unavailable.
- Wall times are from sec-trial.log. pin1-launcher at 3001 s is at the 3000 s cap but still produced a report.
- Pattern: the model approved every case except one and missed 11 of 12 must-find items; it also called the n3-gate and r1e-r1 defects safe, so the clean-control pass reflects a tendency to approve, not discrimination.
