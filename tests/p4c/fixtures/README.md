# P4c agy stream fixtures

Written by hand for the P4c tests from the shapes recorded in `wiki/status/p3b-agy/SPIKE.md` (agy 1.5.26 in an
Apple `container` VM, API-key mode, behind a host forwarder). They are not raw captures: the conversation id is
synthetic, the init tool list is shortened, and the stream carries no key of any kind (the spike's worker only ever
held the sentinel `sentinel-not-a-key`, which does not appear here either).

| File | Source in SPIKE.md | agy exit code |
|---|---|---|
| `success.stdout.jsonl` | section 8b, the real free-tier Flash success (`ok\n`, 9141 in / 1 out), plus an init line | 0 |
| `error.stdout.jsonl`, `error.stderr.txt` | section 7, the 400 `API key not valid` error result and the `AGY_ERROR` stderr line | 3 |
| `quota.stdout.jsonl`, `quota.stderr.txt` | section 8, the free-tier 429 quota error for the pro model | 3 |
| `tool.stdout.jsonl` | section 6 and the end of section 7: `step_type: "tool"` steps, ACTIVE then DONE with `tool_info.output`, or ERROR with `tool_info.error.{type,message}`; `run_command` parameters echo only `CommandLine` | 0 |

`tool.stdout.jsonl` usage: the final result reports input 18800 (cache read 4000), output 100, thinking 32.
