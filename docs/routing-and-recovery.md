# Choose a worker and recover a run

Call MCP `list` before dispatch. For each configured provider, check
`capabilities`, `available`, `setup_ready` and `status`. A capability describes
what a driver supports. Availability, worktree registration, credentials,
image locks, endpoint health and free slots can still prevent a run.

## Route a task

Use `delegate` with the registered linked worktree as `workspace`. For example,
if your configured providers declare `roles = ["builder"]`, pass these arguments.

```json
{
  "task": "Implement compact_ranges in intervals.py. Leave the tests unchanged.",
  "workspace": "/absolute/path/to/linked-worktree",
  "verification": "python -m pytest -q",
  "role": "builder",
  "require": ["offline_verify"],
  "prefer": "cost",
  "wait_seconds": 0
}
```

- `role` considers providers declaring that role, first in the order in
  `[routing]` for the role and then in provider declaration order. Omit the
  role to consider all providers when using `require` or `prefer="cost"`.
- `require` accepts names from `capabilities`. These include `timeout`,
  `container`, `offline_verify`, `local`, `max_steps` and `resume`.
  `max_steps` requires the Claude driver. Host sessions may support `resume`.
  Automatic policy selection considers only contained lanes. Choose an
  eligible host provider by name for a resumable session.
- `prefer="configured"` is the default. `prefer="cost"` puts explicitly
  zero-priced local providers first, then per-token providers ordered by
  their combined configured input and output rates for equal token counts.
  Flat plans, unknown or invalid rates come last. Ties preserve configured
  order. Actual charges vary with token mix, caching, time and retries.
- The selector skips closed, unknown, full or incompatible lanes before work.
  Capability and cost requests also check setup for the requested workspace
  and configured endpoint health. A configured on-demand service may still
  start during admission. Inspect `lane_pick.order`, `skipped` and `provider`.
  The server refuses the task if no eligible lane remains.
- Role or policy selection pins the chosen provider. Omit `fallback` or use
  `"none"`. A named provider takes precedence and cannot be combined with
  `prefer="cost"`. A later failure does not cause a second dispatch to another
  provider. For a separate assessment of the delivered files, use
  [independent review](independent-review.md).

## Wait, reconnect or retry

Keep the `run_id` returned by `delegate`. Poll MCP `await` with that ID.
During cleanup a run can still be `working` with phase `finalizing`. Wait
for a terminal response before using `cancel` to release an idle agent.
Calling `cancel` sooner interrupts the work. If cancellation reports
`cleanup_pending=true`, keep the server running and check for remaining
container resources before reusing the slot.

After a server restart, use `await` with the same ID or request a single
read-only snapshot from the CLI with the same configuration and session root.

```sh
subagent wait-run run-0123456789ab --recover --json
```

Recovery tries the completion file, then a matching final record in the
last 4 MiB of the trace. The trace may lack the full answer or file list.
The `recovered_from` field identifies the source. If neither source contains
a final result, the server checks for a pending receipt.

| State | What to do |
| --- | --- |
| `working` | Another server holds the receipt lock. Poll again. |
| `interrupted` | The server released its lock without a final record. Inspect the worktree and any remaining container resources. |
| `unknown` | Partial trace evidence cannot establish the outcome. Check the original server and worktree. |
| Terminal state | Check `verified`, the command result, required goal rows and actual changes. A completed turn alone is insufficient. |

Missing evidence yields an error. Recovery never replays a task, deletes
or adopts a container, or restores provider sessions. A forced process kill
can leave resources behind. Confirm ownership before any manual cleanup.
Use `continue` only for a live agent with `resumable=true`. For containers
and recovered results, inspect existing changes before sending a fresh
`delegate` request with the context and remaining work.

## Running more than one container

Use separate registered worktrees and one MCP server for concurrent tasks.
Check free provider slots in `list`, the provider and server `max_agents`
limits, and the owner's `[vm].slots` setting. Multiple server processes
share the host's numbered container resources. An open provider may still
have to wait for another run to release a VM slot. If the server refuses
a task because all slots are in use, wait for a release before retrying.

First run one bounded task per provider. When increasing concurrency, stagger
the starts so the first worker finishes setup before the next starts.
A `canary_failed` timeout means the local isolation check missed its deadline.
It does not establish whether the provider was healthy. Each live check
includes container startup and several sequential network tests, each with
a three-second socket timeout. Concurrent starts can exhaust the default
15-second budget. Check the trace for the failed gate and confirm teardown.

If isolated starts pass and concurrent starts time out, reduce concurrency
or allow a longer window in the owner's existing `[vm]` table. This example
keeps every live check enabled. Choose a value based on measured startup
time, up to 600 seconds.

```toml
[vm]
canary = "live"
canary_timeout = 45
```

Keep the run deadline large enough for setup, execution and verification.
A longer canary window cannot fix a reported network leak, an unreachable
bridge or an image mismatch. Resolve those failures before dispatching work.
For `health_failed`, check the provider endpoint and model separately.
The ordinary HTTP health and model catalog requests each have a two-second
timeout. The [local provider startup](local-providers.md) and warm-up
budget uses `cold_load_seconds` within the remaining run deadline.
