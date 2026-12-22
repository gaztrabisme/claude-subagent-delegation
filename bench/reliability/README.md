# Frozen-function reliability benchmark

This benchmark measures function repairs in a small Python context. It extracts
20 functions and their necessary helpers from a trusted Git revision, replaces
each implementation with a broken stub, and supplies one example. Seventeen tasks
come from the product and three from the meeting-scribe benchmark.

The independent suite uses additional inputs in [tasks.py](tasks.py). Expected
outputs and exception classes come from the frozen implementation. The runner
executes only that selected trusted code and the fixed test expressions directly
on the host. It sends a disposable worktree containing the stub, helpers and
public test to a single worker. It never sends the frozen function body or
extra examples to the worker. After copy-back it replays the returned code in
a new network-disabled, read-only verifier container with the original tests.
Treat all returned files as untrusted. Keep them outside the source tree.

## Prerequisites

Use a trusted checkout with the revision in [run.py](run.py) in its Git
history, the owner launcher serving that revision, and this repository
registered for linked worktrees. The registered worktrees must be allowed
to run the production Claude and DSH worker containers with Python 3
verification. The independent verifier needs the locked
`subagent-verify-py:v1` image. Install the development environment, sign in to
Claude Code and arrange access to one DeepSeek and one gpubox lane. The local
credentials remain in the existing launcher. The scripts make paid requests.
Review the source and contracts before running. The economic comparison sends
only the selected fixtures and their generated implementations to Claude Code.

## Run

Set `launcher` to the trusted absolute path of the production MCP launcher and
`trace` to that installation's trace JSONL file. Use a fresh private output
directory. Keep your results if you split the commands across sessions.

```sh
out="$(mktemp -d)"
runner=bench/reliability
.venv/bin/python "$runner/audit.py" "$out" --controls
.venv/bin/python "$runner/economics.py" "$out" plan
.venv/bin/python "$runner/economics.py" "$out" direct
.venv/bin/python "$runner/run.py" "$launcher" "$out" \
  --deepseek 1 2 3 5 8 15 18 9 11 13 16 17 19 20 \
  --gpubox 4 6 7 10 12 14
.venv/bin/python "$runner/economics.py" "$out" review
.venv/bin/python "$runner/economics.py" "$out" isolated
```

Each provider queue is sequential. The two queues may overlap. Use the isolated comparison for a clean
implementation and review context. The original four-task batch is retained
for reproducibility. Task 15 contains a legitimate helper that is the answer
to task 8. Consequently the combined direct implementation and combined
reviews are confounded. The audit records these cross-task dependencies.
The isolated pass makes four direct implementation calls and eight separate
reviews. Each sees only its own task. Both paths share the same short plans
from the planning call, which saw all four fixtures. A single
attempt has a 150-second worker deadline and no fallback. If a batch exits
early, check the trace before rerunning only the outstanding task numbers.
Run at most one fresh retry per failed task on the same provider, with the
same inputs and a generic reminder to read the public test. For example,
if DeepSeek task 1 and gpubox task 7 failed, use the following command.

```sh
.venv/bin/python "$runner/run.py" "$launcher" "$out" --retry --deepseek 1 --gpubox 7
```

After retries, compare all six local tasks and run the final audit.

```sh
.venv/bin/python "$runner/economics.py" "$out" plan --local
.venv/bin/python "$runner/economics.py" "$out" direct --local
.venv/bin/python "$runner/economics.py" "$out" review --local
.venv/bin/python "$runner/audit.py" "$out" --trace "$trace" --evidence "$out/evidence.json"
```

The audit verifies the original
run records against trace and done files, replays returned code and checks
the fixture, prompt, test and answer hashes. The two review labels
identify separate Claude Code calls. The model sees each set without provider names.
The primary sample covers four first attempts. The secondary sample covers
all six original local assignments, including the latest retry or an empty
candidate for a missing delivery. Reviews are advisory. Acceptance requires
successful public verification, a completed and verified durable record,
a change confined to the requested file and a passing independent replay.
The runner waits for the durable record before releasing an agent. The original
2.1.0 campaign added this wait after observing a cancellation during teardown.
Inspect all model review text for private material before sharing evidence.

## Interpret cost

The primary matched sample is fixed in [economics.py](economics.py). A CLI invocation
produces short plans for all four tasks. Charge that measured plan once to
each alternative. The direct path implements all four functions in a single
CLI response. The delegated path dispatches four separate MCP jobs from
Python and incurs no additional model call to route them. Both paths receive
the same specifications, plans, module text and public examples. Each has
a separate one-call review. Count actual recorded retries. Report failures
even if a retry later passes.

For the secondary sample, local workers received the authored contract
directly without a model planning call. An additional planning call was used
for the direct comparison after local dispatch. Charge it only to the direct
path for measured spend. The equal-plan sensitivity adds this same measured
amount to the local path. The local cost-per-delivery denominator excludes
failed deliveries while the numerator includes all attempted work.

Use the CLI-reported USD values and the configured worker estimates from
the trace. These measure model use, not the operator's cash bill. The local
tariff excludes hardware and energy. The experiment omits the engineering
time to define the tasks, create this harness and intervene. The sample is
too small to extrapolate to other providers, repositories, batch sizes or
model pricing. Compare quality before interpreting savings.

## Unattended 2.2.0 wheel qualification

[qualify.py](qualify.py) uses a separate, unpromoted wheel install and private
session root. It checks the package against the wheel and source checkout,
compares controls and frozen test hashes with the [reference manifest](reference-hashes.json),
then records the campaign policy before calling any provider. It does not
reuse implementations, feedback, costs or cross-task plans from the earlier
campaign. In particular, task 8 and the fixture that contains its helper are
never sent together. Run this from the matching trusted source checkout
with Python 3.11+, a populated uv cache and the matching local image lock.

The manifest ships with the runner so a filtered export needs no private
run logs. It contains only the source revision, task numbers, stub and suite
hashes and expected control outcomes. Use a trusted checkout containing the
manifest's Git revision. If your export has no Git history, obtain that
revision from the release owner before running the benchmark. To regenerate
the hashes, call `fixture(n)` from [run.py](run.py) for each task and apply
`digest` to the returned stub and full suite. The control step below checks
the stub fails and the frozen implementation passes each suite.

The Mac operator needs configured and running DeepSeek, gpubox and oMLX
endpoints. This qualification assumes the corresponding owner tables in
`~/.config/subagent/config.toml` with each provider's model, API variable
name and endpoint. Local admission requires the requested model to be
available. The harness copies selected non-secret settings into its own
private config. It does not install service startup hooks.

Use a private executable `gate_launcher` outside the repository which takes
two arguments, the isolated XDG config directory and the installed MCP
executable. It must set `XDG_CONFIG_HOME` to the first argument, load only the
three selected provider credentials through your existing trusted mechanism,
unset inherited `SUBAGENT_CONFIG` and `SUBAGENT_SESSION_ROOT` overrides, and
exec the second argument without printing anything. The regular production
launcher pins a different process and is unsuitable for testing an
unpromoted wheel. Do not store credential values in scripts or arguments.

```sh
out="$(mktemp -d)"
wheel=dist/subagent-2.2.0-py3-none-any.whl
runner=bench/reliability
baseline="$runner/reference-hashes.json"
.venv/bin/pytest -q "$runner/test_schedule.py"
.venv/bin/python "$runner/audit.py" "$out" --controls
.venv/bin/python "$runner/qualify.py" "$wheel" "$gate_launcher" "$out" "$baseline"
```

The last command invokes real providers and can incur charges. Keep the
single output directory and all failures. Each attempt runs on a fresh
linked worktree and has a 240-second worker deadline. The live VM canary
has a 45-second timeout. Caller launches are at least ten seconds apart,
with one active job per provider. The initial assignment repeats DeepSeek,
gpubox, oMLX, DeepSeek in task number order. The queue dispatches the earliest
eligible job. A failure goes to the back of the queue with the next
provider in the DeepSeek → gpubox → oMLX → DeepSeek cycle. The only retry
feedback is a fixed reminder to read the public test. The maximum is
three attempts per task, or 60 total. Each MCP delegation explicitly
disables provider fallback.

Run the audit even when qualification misses the target. Declare manual
intervention by entering all affected task IDs as a comma-separated list,
or `none` only when no task required intervention. A resumed job, prompt
change, worker edit, special per-task provider selection or operator repair
counts as intervention. Retain interrupted campaigns separately. Never
restart and discard the history.

```sh
.venv/bin/python "$runner/release_audit.py" "$out" "$wheel" "$out/evidence.json" \
  --manual-tasks "$manual_tasks"
```

The audit checks schedule, terminal records, raw trace, test and returned
file hashes, and replays every eligible return independently. The threshold
is at least 19 of 20 accepted tasks with at most one manually assisted task.
Also report the stricter fraction of tasks needing any retry. Inspect
`plan.json`, the append-only `attempts.jsonl`, final `result.json` and audited
`evidence.json`. A missing event, unexplained dispatch, failed replay or
incomplete ledger must be investigated before reporting a pass.

### Reuse the external queue

[The queue](schedule.py) is application-side Python. MCP provides each
delegation, status wait and cancellation. The caller owns validation,
retry policy, logging and workspace allocation. Import `schedule` with
the benchmark directory on the Python import path and supply an asynchronous
callback.

```python
from schedule import schedule


async def process(attempt):
    workspace = await allocate_fresh_workspace(attempt.job, attempt.number)
    result = await delegate_and_wait(attempt.provider, workspace, fallback="none")
    accepted = await independent_check(result, workspace)
    await record_attempt(attempt, result, accepted)
    return accepted


results = await schedule(
    job_ids,
    ["deepseek", "gpubox", "omlx", "deepseek"],
    process,
    max_attempts=3,
    gap=10,
)
```

Implement the four application functions for your project. Return false
only when repeating the job in a fresh workspace is safe. An unhandled
callback error stops the scheduler. Before retrying interrupted work,
inspect existing run IDs and release or wait for active workers.
