# P4d dsh stream fixtures

Written by hand for the P4d tests from the event shapes recorded in `wiki/status/p4/L-DSH0.md` (dsh 0.2.2-rc.5 on
node:24-slim in an Apple `container` VM, sentinel key, host-side listener). They are not raw captures: the session id
is synthetic, the tool result shows the image's `worker` user instead of the probe's `node` user, and no stream
carries a key of any kind.

| File | Source in L-DSH0.md | dsh exit code used |
|---|---|---|
| `success.stdout.jsonl` | section 4 (one `bash` tool call and its result) and section 7 (kinds `session`, `status`, `tool_call`, `tool_result`, `text`, `final`); step usages 120/6 and 80/4 give the probe's translated total of 200 in / 10 out | 0 |
| `error.stdout.jsonl` | sections 3 and 7, the 401 run: a step with no usage, then `reason {kind: "error", error {message, code: "AUTH", status: 401}}`; DshTranslator gives `AUTH: Authentication Fails (sentinel)` | 1 |
| `final_only.stdout.jsonl` | section 7: a completed turn whose text arrives only in the `final` event (no `text` event), usage 50/3 | 0 |

No guard-ready nonce line appears in any stream: an unpatched dsh run emits none (L-DSH0 section 7).
