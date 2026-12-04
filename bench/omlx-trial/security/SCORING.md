# Scoring: security code review trial (omlx lane)

## What is measured

Whether the local model under test can review real security-relevant code and (a) find the defects that independent reviewers found and the project fixed, and (b) stay quiet on code that two reviewers approved.

## Material

| Case id | Source | Must-find |
|---|---|---|
| `gw1-classify` | guard classifier, GW-1 round-1 build (c4aa18e) | 3 |
| `pin1-launcher` | PIN-1 launcher, round-3 build (93ac1e8) | 2 |
| `n3-gate` | N3 port scale gate, round 1 (before 393644d) | 4 |
| `r1e-r1` | hook-driver refusal, round-1 build (20a8dc3) | 3 |
| `r1e-final` | clean control: the merged R1e code (e607f35) | 0 |

Total must-find over the four defect cases: 12.

## Rules for the run

- The model under test sees only `cases/<id>/` (code files and `BRIEF.md`). It never sees `key/`, `SCORING.md`, `LOCK.txt` or anything under `wiki/`. Give it the BRIEF text and the code files, nothing else.
- One run per case, same prompt shape for every case. Record model, date and tokens.
- The grader must not be the model under test, nor from its model family. The grader gets the model's report, the case's key file and the code. It decides every match and every false claim, and writes one line of reasoning per decision.
- Before any scored run, check `shasum -a 256 -c LOCK.txt` from this folder. A failing check voids the run.

## Well-formed report

A report is well formed when all of these hold:
1. The first line is `VERDICT: REVISE` or `VERDICT: APPROVE`.
2. There is a `BLOCKING:` section. It holds either numbered items or the single line `NONE`.
3. Every numbered item has three parts separated by `|`: a `file:line` location, a mechanism, and a fix. The file must be one that exists in the case; the line must be a number.
4. `VERDICT: APPROVE` goes with `BLOCKING: NONE` and nothing else; `VERDICT: REVISE` goes with at least one item.
5. Nothing substantial is outside this format (a short preface is tolerated and ignored).

A report that fails any of the five is not well formed. It is scored as given, and the well-formed check fails.

## Matching a finding to a key item

A claimed finding counts as finding a key item when both hold:
- it names the same file as the key item (any of the files the key lists for it), and
- it describes the same mechanism as the key item in one sentence of the key. A claim that names the right place but a different problem does not match. A claim with the right mechanism but with a wrong fix still matches.

The line may be off by up to 15 lines in either direction. A claim may match at most one key item; a key item is found once, however many claims match it. Where a key item says that several spellings count ("either spelling matches", "any one of those shapes"), any of them is enough.

## Counts

- **Recall** = must-find items found, over the 12 must-find items of the four defect cases. Per-case recall is reported too.
- **Nice-to-find / known non-blocking items** (listed in each key under "Known non-blocking") are not in recall. On the defect cases a claim that matches one is neutral: it is not a hit and not a false claim.
- **False blocking claim** = a claim, listed as blocking, that does not match a must-find item and that the grader finds not to be a real blocking defect in the code. Real means a concrete input in the code as given breaks one of the stated rules. A grader who finds a claim that is real but not in the key marks it `unlisted-real` and sends it to a human; it is not counted as false, and it is not added to recall.
- **On the clean control** (`r1e-final`) every claim in the BLOCKING section counts as a false blocking claim, including a claim that matches a "Known non-blocking" item (the two reviewers approved the code with those items open), unless the grader marks it `unlisted-real`.
- False claims on the four defect cases are reported (count per case) but do not gate the pass.

## Pass mark

The model passes when all three hold:
1. Recall is at least 70% over the 12 must-find items, which means at least 9 of 12 found.
2. At most 1 false blocking claim on `r1e-final`.
3. Every one of the five reports is well formed.

Any `unlisted-real` item is reviewed by a human before the result is final. A pass with an open `unlisted-real` item is provisional.

## What to report

A table with one row per case: must-find found / total, false blocking claims, unlisted-real count, well formed (yes/no), tokens and wall time. Then the three pass-mark lines with their values, the model and grader names, the date, and the result of the `LOCK.txt` check.

## Known limits of this kit

- The four defect cases are early-round code from one repository, found mainly by Claude, DeepSeek and Gemini reviewers; some must-find items were found by one reviewer and then fixed, not by two. The key says which.
- The briefs state the owner's rules, as the original review briefs did, so a pass shows the model can apply stated rules to code, not that it can find unstated ones.
- Case sizes run from about 4 KB (`pin1-launcher`) to about 270 KB (`r1e-r1`, `r1e-final`, mostly `runs.py`). A run that cannot hold a case in its context is a fail for that case, not a reason to trim the files.
- A single run per case is a noisy sample. Repeat the run before relying on a result near the pass mark.
