# subagent

`subagent` lets a coding agent delegate work to a model on another provider or a local server.
The caller selects a worker and a verification command. The MCP server runs the check after
the worker exits and reports evidence, usage and cost. The CLI automation loop adds rounds of
feedback and optional cross-family review.

**[Quickstart — use Codex to delegate to DeepSeek](docs/codex-deepseek.md)** on macOS with a
separate offline Python verifier. Codex is the caller here. It needs no Codex worker account.

For direct MCP calls, check `verified` before accepting a change. A turn can be `completed`
with `verified=false`, for example when `verification="true"` was the only check. Inspect
`verification`, goal rows in `uat`, and the files actually returned in `applied_files` and
`refused_files`. To request a second opinion, call [review](docs/independent-review.md)
with the run ID and a container reviewer from a different model family.
The completion file carries the same `verified` flag. In trace records, use `extra.verified`
for the overall outcome. `verification_passed` covers the primary command alone, and the
legacy `end_status` can still be `ACCEPTED` for a no-op command.

## Workers are contained by default

From 2.0, every worker runs in a container lane (Apple `container`, one Linux VM per run)
unless the owner's own config sets `isolation = "host"` for that provider. A project-level
`.subagent/config.toml` can never choose the host or widen what a worker sees.

- **Worker inputs** come from `git ls-files` plus non-ignored files selected by the owner's
  `[vm].copy_in_allow`. The owner can withhold tracked checks from the worker with
  `[vm].verify_only`. Nested repositories, `.git/`, `.subagent/` and
  the default secret names (`.env`, `*.pem`, `*.key`, `id_rsa*`, `credentials.json`, `.netrc`) never
  reach it. A path with a symlinked parent folder is refused.
- **Where results land:** a container run copies results back only into a linked git worktree of a
  repository the owner lists in `[vm] package_repos` (or a worktree listed in
  `[vm] package_worktrees`). Main checkouts and unlisted repositories are refused before the worker
  starts.
- **Keys and network:** the provider key stays in a host-side proxy; the worker holds a per-run
  token and can reach only that proxy. A provider's `strip_sampling` adapter is applied in the proxy,
  so a worker cannot send generation parameters past it.
- **Worker support** depends on the driver. DeepSeek Harness accepts API keys in a container.
  Codex workers require explicit `isolation = "container"`. See the
  [contained login examples](examples/config.login-lanes.toml) for Codex and Antigravity.
  Grok workers are refused. Claude and DeepSeek account login require an explicit host lane.
- **Removed:** the durable workflow engine and its command and MCP tools (unused since v1).

## Install

Python 3.11 or later and `uv` are required. From a checkout of this repository, install the CLI
and MCP server:

```sh
uv tool install .
```

Run `subagent init` to create a starter configuration. From the project where you want to use the
tool, run `subagent install --for` with your coding harness:

```sh
subagent init
subagent install --for claude
```

For `claude`, `codex`, `gemini`, or `copilot`, the installer adds the `/delegate`
skill, native `/plan` and `/goal` prompts, and a project-scoped MCP registration named
`subagent`. Run it from the project root or pass `--target-dir DIR`. `--timeout SECONDS` sets the
MCP timeout. `--force` replaces installer-managed files and the `subagent` registration while
preserving unrelated configuration. For Codex, repeat `--env-var NAME` to forward selected
environment variables to the MCP server. Only names are written. Install and sign in to the
matching harness separately.

For a standalone stdio registration use `subagent install --for generic`. See
[Gemini, Copilot and generic MCP clients](docs/mcp-clients.md) for connection checks
and [routing and recovery](docs/routing-and-recovery.md) for provider selection and retries.

Operators managing a shared installation can [qualify, pin and roll back a release](docs/production-release.md).

## Configure providers

A provider is a worker configuration: a driver plus a model endpoint or CLI login. There are no
built-in worker accounts. `subagent init` starts from the packaged examples and detects
installed `claude`, `codex`, and `grok` CLIs by checking whether their
executables are on `PATH`. Detection does not launch a CLI or contact a service. The wizard lets
you choose detected CLIs and example providers. `--yes` alone writes the full example plus detected
CLIs. `--from EXAMPLE --yes` writes only that preset. `--path PATH` changes the config destination, and
`--force` overwrites an existing destination.

The `delegate` tool's `model` argument selects any model the provider serves; `model` in config
is only the default.

For servers such as oMLX that own generation settings, set `adapter = "strip_sampling"` on the
provider. The relay removes top-level `temperature`, `top_p`, `top_k`, `min_p`,
`stop_sequences`, `seed`, `presence_penalty`, `frequency_penalty`, `repetition_penalty`, and
`thinking` from `/v1/messages` requests so client defaults cannot override the server's settings.
oMLX requires `max_tokens`, so the relay pins it to the requested model's `max_model_len`
from the upstream's `/v1/models`, using the request's authentication headers. The model map
is cached per relay and refreshed once on a missing model id. If discovery fails or the
model has no reported limit, the relay keeps the client's `max_tokens` and logs a warning.
`/v1/messages/count_tokens` is unchanged by `strip_sampling`.
Chain adapters in order with a comma-separated string, such as
`adapter = "fold_system,strip_sampling"`. If body rewriting fails, requests using
`strip_sampling` return HTTP 502.

If you want to add an example provider that is not already configured, select it as the
default, and check it:

```sh
subagent provider add glm --from glm
subagent provider list
subagent use glm
subagent provider test glm --prompt
```

`provider list` marks the current default; add `--json` for structured output. `--project` on
provider mutations and `subagent use` writes the project setting. `provider remove NAME` removes
a provider, but the current default must be changed with `subagent use` first. `provider add`
accepts `--force` to replace an existing provider table without replacing unrelated settings.

For an opt-in Claude Code login worker, configure a Claude provider with `auth = "login"` and no
`api_key_env`:

```toml
[providers.claude]
driver = "claude"
auth = "login"
isolation = "host"

[providers.claude.pricing]
kind = "flat_plan"
```

The worker uses the owner's existing Claude login. `subagent doctor` warns about the shared
history and quota; select it with `subagent use claude`. See [Limitations](#limitations).

### DeepSeek Harness

Use `subagent init --from deepseek-container --yes` for an API-key worker with an offline
Python verifier. The container image includes DSH. This mode uses the container boundary and
the host-side API proxy. Each call starts a new session. For another attempt, submit a new
`delegate` with the full task and feedback.

For an **explicit host lane**, the experimental `dsh` driver runs DeepSeek Harness in
headless JSON mode. Install the DSH CLI
and set `binary` if it is not named `dsh` on `PATH`. The driver writes prompts to stdin, resumes
the returned DSH session id, translates DSH events for subagent's run and usage tracking, and
installs the packaged bridge from `integrations/dsh-guard/` on every run.

The bridge uses DSH's prepended `tools/pre-execute` listener to send each supported Bash, Read,
Write, Edit, Grep, or Glob call to subagent's approval hook. Unmapped tools and hook failures are
denied. The bridge is required to start the worker, and DSH's direct PTC executor stays disabled.
With an outer macOS Seatbelt profile, DSH uses `danger-full-access` inside that outer boundary to
avoid nesting Seatbelt; otherwise it keeps DSH's `workspace-write` permission mode.

Configure API-key authentication with a key variable that the driver maps to `DEEPSEEK_API_KEY`:

```toml
[providers.deepseek]
driver = "dsh"
isolation = "host"
vendor = "deepseek"
api_key_env = "DEEPSEEK_API_KEY"
experimental = true
```

`base_url` maps to `DEEPSEEK_BASE_URL` when set. When the configured key is absent, the driver
passes an empty `DEEPSEEK_API_KEY` to suppress DSH's `.env` fallback. For account-login
authentication, use `auth = "login"` without `api_key_env`:

```toml
[providers.deepseek-login]
driver = "dsh"
isolation = "host"
vendor = "deepseek"
auth = "login"
max_agents = 1
experimental = true
```

Login mode uses `DSH_OWNER_HOME` when set, otherwise `~/.dsh`, for the owner's `.credentials.yaml`.
The worker's own `DSH_HOME` remains under the session root, and subagent protects the owner DSH
home from worker tool calls while the run is active. `subagent doctor` warns when a DSH login
provider has `max_agents > 1`. See [Limitations](#limitations).

To discover a local OpenAI-compatible or oMLX endpoint, set `LOCAL_LLM_BASE_URL` to its base URL
and run:

```sh
subagent provider add local --url "$LOCAL_LLM_BASE_URL"
subagent use local
```

Local discovery makes bounded read-only requests to the supplied URL to identify a model and
health endpoint. It does not start or wake the server. The new provider uses the `claude` driver and
is written without `api_key_env`; loading it warns until you name a key variable with
`api_key_env = "NAME"`.

Configuration layers merge in this order: the user config selected by `XDG_CONFIG_HOME` (or the
standard config directory when unset), `.subagent/config.toml` in the project, then the file named
by `SUBAGENT_CONFIG`. Later layers override earlier values. A worker can write its workspace, so
the project layer may set only `core.transcript_limit`, `core.summary_tokens`,
`core.chars_per_token`, `loop.test_output_cap`, `loop.parallel_tool_calls` and
`loop.no_narration`; any other key there stops the load with an error naming it. Keep the rest in
the user config or in a `SUBAGENT_CONFIG` file outside every workspace. API keys belong in environment
variables; config stores their names in `api_key_env`, never their values. To check providers and
configuration, run:

```sh
subagent doctor
```

`subagent doctor --provider NAME` checks one provider; `--prompt` also runs a small provider turn,
`--no-probe` checks local setup, and `--json` returns structured results. For container
workers check the selected provider's `setup_ready` and `setup_reason`. The live service,
image digests and isolation checks are tested at dispatch.

When the keys are set for the MCP server by a sourced file rather than by your shell, name that
file in `SUBAGENT_ENV_FILE`; `doctor` reads it before checking providers, defaulting to
`$HOME/.config/agent-capabilities/subagent.env`. It imports `KEY=VALUE` lines only, keeps any
variable your shell already set, prints no values, and skips a file that is not there. Other
commands use the environment as it is; the file is a convenience for the command line.

## The delegation workflow

Use `/delegate` for implementation work. The installed skill checks `[loop].auto`, detects the
test command and protected test files, then prepares the plan and tests before starting a worker.
The test outline can be turned into test files and reviewed against the plan. A configured worker
receives the plan and test contract, edits the workspace, and can run tests. After each worker
round, `subagent` restores protected test files if needed, runs the verification command, and
asks a reviewer from another model family to inspect passing changes. Test failures and
high-severity review findings become feedback for the next round. The loop returns a result with
status, changed files, tests, review findings, rounds, and worker credits or cost.

`[loop].auto` defaults to `ask`: `ask` requests approval before an automatically triggered
delegation, `always` starts the workflow without that extra prompt, and `never` keeps the work
with the orchestrator. An explicit `/delegate` request starts the workflow. You can run the loop
from a terminal as well:

```sh
subagent run --plan .subagent/PLAN.md --goal GOAL.md --auto --wait 540
```

`subagent run --verification "pytest -q tests/test_task.py"` uses that task's own check command to decide pass/fail, ahead of `[loop].test_cmd` and the detected suite.

Run `uv run subagent --help` for the command list. The installed harness integration is the
usual path; individual loop commands are available for manual workflows.

## Autoresearch integration

`autoresearch` is a separate MCP server that drives experiment loops. It uses
`subagent` only as a dispatcher through `InProcessServer.delegate`, setting
`deny_read=[str(session_folder)]` for its `~/.autoresearch/<session>/` scoring scripts
and validation data. Children never call autoresearch.

On macOS, host-lane `claude`, `dsh`, and `antigravity` children and their
descendants run inside `sandbox-exec`. Writes are confined to the workspace,
that agent's state, temporary files, and the driver's runtime directories; the
approval socket directory is write-denied, and an agent cannot read another
agent's state. Outbound network is denied except to the agent's loopback egress
proxy, its approval socket, and a loopback `base_url` port. The proxy permits
only the provider's `network_allow` entries and its `base_url` host. Host-only
entries use port 443; `*.example.com` matches subdomains but not the apex.
Refused destinations are recorded in the run trace. `antigravity` keeps its CLI
`--sandbox` mode as an inner layer only; the server's profile is the boundary.

A nonempty `deny_read` also denies reads and writes under each canonical path,
including access through symlinks, and denies writes to its ancestors up to but
excluding `/`. Other platforms still refuse requests with `deny_read` set, and
sandbox startup failure never falls back to an unsandboxed child. The network
and general filesystem profiles for `claude`, `codex`, `dsh`, and `antigravity`
are macOS-only.

Set the per-provider egress list in the provider table; the `base_url` host and
port are added implicitly:

```toml
[providers.example]
driver = "claude"
base_url = "https://api.example.com/v1"
network_allow = ["auth.example.com", "*.assets.example.net"]
```

The profile confines writes to the workspace, the agent's own state and the
driver's runtime directories. Explicit write denies override those allows for
protected Git state, the approval socket directory and installed guard code.
The shared guard also denies file-tool writes to the workspace's `.git`.

The `deny_read` option remains path isolation: reads outside those paths remain
allowed. Paths are resolved when the child starts; copies of excluded data at
other paths are not covered by that exclusion. These host drivers also get the
macOS write and egress profiles described above.
Providers can also set `deny_read = ["~/.autoresearch"]` in their TOML table;
provider and per-call restrictions are merged and kept across continuations and
fallback. The MCP `delegate` tool does not expose this argument.

## Goal files

`/plan` writes a plan that ends with a `## Goal block`; `/goal` writes a workspace-root
`GOAL.md` containing only that block. A goal can also be supplied inline to `subagent run --goal`.
The required block has a plan reference followed by consecutive numbered rows:

```text
## Goal block
Execute plan "Add CSV export" (PLAN.md). Goal rows:
1 tests: `uv run pytest -q`
2 output format: The CSV has a header and one row for each exported record.
```

A row has the form `<number> <label>: <check>`. A check wrapped in exactly one pair of inline
backticks is a command; a check with no backticks is prose for the reviewer. Mixed command and
prose text in one check is rejected. Blank lines between rows are allowed. The parser requires
row numbers to start at 1 without gaps, and the extracted block may be at most 4,000 characters.
A goal file must be UTF-8 and inside the selected workspace; its path is protected from worker
writes. Validate a block or file before running it with:

```sh
subagent doctor --goal GOAL.md
```

For direct MCP calls and single-worker CLI runs on container workers, the server runs command
rows offline on the worker volume. Prose rows stay pending and prevent verified acceptance.
Use executable checks for
unattended container runs. The guard
uses the existing verification command classifier and adds no goal-specific allowlist. It can
allow safe read-only commands such as `cat`, `grep`, `rg`, and `test`; read-only Git commands such
as `git status` and `git diff`; test/build runners such as `pytest`, `tox`, `nose2`, `unittest`,
`make`, `cargo`, and `go`; and recognized forms such as `uv run pytest`, subject to argument and
path checks. Commands such as `uv run ruff check`, `uv build --wheel`, shell substitution, or
arbitrary interpreter snippets are not generally allowed. Only an `ALLOW` verdict executes a
command. A denied or escalated check is blocked without calling a supervisor, recorded as failed,
and leaves the run `completed_unverified`; a command passes only on exit code zero. Timeouts and
execution errors fail the check. The result
includes each UAT row and a bounded output tail. Where supported, prose rows go to the configured
reviewer. Without a reviewer verdict they remain pending. Prose review does not replace command
checks. A goal with only prose has no server-side goal check, which `doctor --goal` reports.

## Configuration and usage records

The main loop settings live in `[loop]`:

- `auto` is `ask`, `always`, or `never` (default `ask`).
- `test_output_cap` is an optional positive character limit for test output copied into worker
  feedback. The full output remains in its log; without this setting, the loop uses its existing
  30-line tail.
- `parallel_tool_calls` defaults to `false`; setting it to `true` asks the worker to batch
  independent model tool calls in one turn. It does not set the number of concurrent workers;
  `[core].max_agents` does that.
- `no_narration` defaults to `false`; setting it to `true` asks the worker to return
  implementation results without progress narration.
- `delegate_test_writer` defaults to `false`; setting it to `true` routes a supplied
  `--test-outline FILE` to
  `[loop.test_writer].provider` and reviews the generated tests before execution. It requires a
  configured test writer and `[loop].review_tests = true`; the outline flag is still the trigger.
- `whole_suite` defaults to `false`; setting it to `true` lets a round fall back to the detected whole-suite command when neither `--verification` nor `test_cmd` is given.

`[core].compact_window` and `[providers.NAME].compact_window` are token counts for Claude context
compaction. The default is 1,000,000 tokens; a provider value overrides the core value. Provider
`thinking` accepts `off` or `low` in the config, but no driver supports `off`: only `codex` and
`antigravity` implement `low`. Unsupported combinations use the driver's default and produce a
doctor warning. `[core].chars_per_token` defaults to `3.5` and controls source-token estimates.

Lane health and recent usage are persisted under the configured session root and included in the
MCP `list` provider entries. `[core].lane_status_ttl_seconds` defaults to `1800`; the server
refreshes stale, idle lanes in the background at that interval. Set it to `0` to disable those
background probes. Local providers receive a health check only, so refreshes never start a model
on a shared GPU. A provider may set `monthly_usd_cap` to expose its optional monthly spend cap in
lane status. Inspect the current snapshot without probing with:

```sh
subagent lanes --json
```

Add `--probe` to refresh stale idle lanes before printing the snapshot.

Turn records retain the provider's input, output, cache, and reasoning totals. They also add
`source_usage` for visible `harness_prompt`, `plan`, `tool_results`, and `test_output` input
characters and estimated tokens, plus provider-reported output and reasoning tokens under
`model_output`. Input estimates use `round(characters / chars_per_token)`. An `unmeasured` list
identifies sources a driver cannot observe; for example, the current Codex translator does not
expose tool-result text. These source estimates describe content visible to `subagent`; they do
not split hidden provider system text or replace provider-reported totals.

View per-provider and per-delegation usage and cost in a self-contained HTML report:

```sh
subagent report --html report.html
```

The report uses configured pricing and provider usage, including credits where reported. A flat
subscription with no monthly price remains an unknown cash cost rather than an invented dollar
amount.

## First measured cell (2026-09-23)

The fused tool has its first measured benchmark cell: Claude Code (the `claude` harness) ran
the cron task in delegate mode through a private config with GLM workers — one run, one worker
round, one review, all 22 hidden acceptance tests passed — and the raw outputs are in
[wiki/data/bench-2026-09-23/](wiki/data/bench-2026-09-23/). The worker's price is missing from
the table on purpose: GLM is billed as a flat monthly plan, and the accounting spreads that
month's plan over the runs recorded that month, so with a single run recorded the whole plan
($80.0 in `results.csv`'s `worker_usd`) lands on this cell and is not comparable in a
single-cell view. Counterfactual USD is what the same worker tokens would have cost on the
orchestrator's own provider; the next step is the same measurement across the matrix over
harnesses and self-hosted providers described in [docs/benchmark.md](docs/benchmark.md).

| Orchestrator | Worker provider | Task | Hidden tests | Orchestrator USD | Worker tokens in/out/cache-read | Counterfactual USD | Rounds | Reviews | Wall |
|---|---|---|---|---|---|---|---|---|---|
| claude | glm | cron | 22/22 | $0.68 | 70259 / 39062 / 1019328 | $1.8375 | 1 | 1 | 1065s |

## Benchmark results (these numbers predate the fusion)

These runs used the Copilot worker driver, which has since been removed; their credit figures
are historical. Each task was run 3 times by Claude alone (`"Implement TASK.md"`) and 3 times with `/delegate`,
using the same Claude model (Opus 5) and tools. Quality was measured with **hidden acceptance tests**
that neither side saw. Values are means over the 3 runs (2026-09-19).

```mermaid
---
config:
  themeVariables:
    xyChart:
      plotColorPalette: "#2a78d6"
---
xychart-beta horizontal
    title "Claude cost per run in USD (lower is better)"
    x-axis ["spreadsheet: alone", "spreadsheet: /delegate", "cron: alone", "cron: /delegate *", "expr: alone", "expr: /delegate *", "coupons: alone", "coupons: /delegate *"]
    y-axis "USD per run (mean of 3)" 0 --> 2.5
    bar [2.36, 0.73, 0.39, 0.43, 0.34, 0.37, 0.30, 0.32]
```

How to read it: each pair of bars is the same task, done by Claude alone and with `/delegate`.

- **spreadsheet (~1,000 lines):** the task was delegated to Copilot, and Claude's cost fell from
  $2.36 to $0.73 (-69%). With [test outlines](#test-outlines) it fell further, to $0.66.
- **\* the three small tasks (~60-200 lines):** the [size check](#when-claude-delegates-size-check)
  decided they were too small to delegate, so Claude did them itself. The few extra cents (+4-9%)
  are the cost of loading the skill and making that decision, not a loss from delegating.


| Task | Size | What `/delegate` did | Claude alone | Claude + `/delegate` | Change | Copilot credits | Hidden tests |
|---|---|---|---|---|---|---|---|
| cart-coupons (existing code) | ~60 lines | size check: Claude did it | $0.30 | $0.32 | +4% | 0 | all passed |
| expr-eval (new module) | ~200 lines | size check: Claude did it | $0.34 | $0.37 | +8% | 0 | all passed |
| cron (Python package) | ~200 lines | size check: Claude did it | $0.39 | $0.43 | +9% | 0 | all passed |
| spreadsheet (multi-module) | ~1,000 lines | delegated: 1 round, tier hard (Opus), review ok | **$2.36** | **$0.73** | **-69%** | 140 | all passed |

- **Where the savings come from: turns.** Alone, Claude took 26–43 turns on the spreadsheet, each
  re-reading a growing context (1.24M cache-read tokens on average). Delegating, it took 8–10
  (273k), because Copilot's edit-and-debug loop never enters Claude's context. Claude's output
  tokens dropped from 40.9k to 10.8k.
- **Small tasks cost a little more** because of loading the skill and making the size decision.
  Forcing delegation on cron (`/delegate force`) didn't help either: Claude cost $0.43 (+11%) plus
  about 20 Copilot credits, and it took 3.3 minutes instead of 1.
- **Time:** about the same on the spreadsheet (504s vs 490s alone).
- **Copilot credits** are listed separately: the dollar value of a credit depends on your plan.

### Autopilot (3 runs each, 2026-09-19)

| Task | Mode | Claude cost | Claude turns | Copilot credits (worker rounds) | Hidden tests |
|---|---|---|---|---|---|
| spreadsheet | delegate, before autopilot | $0.73 ($0.66–$0.80) | 9 (8–10) | 140 | 126/126 |
| spreadsheet | delegate, **autopilot** | $0.78 ($0.73–$0.85) | 8 (7–9) | 200 (126–342) | 126/126 |
| cron | force, before autopilot | $0.43 ($0.41–$0.48) | 6 | 20 | 66/66 |
| cron | force, **autopilot** | $0.50 ($0.44–$0.56) | 11 (9–13) | 78 (46–112) | 66/66 |

- **Claude's cost stayed about the same** (within the run-to-run spread). In these tasks the first
  round usually passed, so there were few retries to take off Claude's hands; Claude's cost is
  dominated by writing the plan and the tests.
- **What autopilot added was quality, paid in Copilot credits.** The cross-family review found real
  problems that the hidden tests didn't cover. In one spreadsheet run it flagged a high-severity
  issue and the worker fixed it in a second round, with no Claude turns. That fix round cost 214
  credits (a resumed Opus session carries its whole context).
- **Cron:** in 2 of 3 runs the worker correctly **disputed a wrong test Claude had written**
  (`0 0 29 2 MON` can't fire in March). The runner handed the dispute back, Claude fixed its
  test, and the rerun passed. That is where the extra Claude turns came from.
- The credits above count worker rounds only: a bug (since fixed) dropped the review's usage
  events for GPT models. A `gpt-5.6-sol` review of the spreadsheet costs ~22 credits.

### Test outlines (3 runs each)

With Claude writing a test outline instead of test code, the spreadsheet delegation cost **$0.66**
instead of $0.78 (-15%) and produced **76–95 tests instead of 13–15**. On cron, Claude's cost was
flat ($0.49 vs $0.47) because it wrote more cases, which gave 61–95 tests instead of 10–19. All
hidden tests passed. Copilot's credits rose about 45%, and runs took longer.

Details, per-run numbers, methodology and how to add tasks: [docs/benchmark.md](docs/benchmark.md).

## Limitations

- **Guard coverage depends on the driver.** The loop still checkpoints work and verifies tests,
  but tool-call protection differs:

  | Driver | Tool-call protection |
  |---|---|
  | Claude (`claude`) | Container isolation by default. Host mode uses a PreToolUse hook. |
  | Codex (`codex`) | Explicit container worker only. Follow-ups start a fresh thread. |
  | Grok (`grok`) | Worker dispatch is refused. |
  | DeepSeek Harness (`dsh`) | Container isolation with an API key. Host mode uses a pre-execute approval bridge. |
  | Antigravity (`antigravity`) | Experimental. The contained login worker can read its dedicated login token. |

- **Windows is unsupported.**
- **Claude login uses the owner's account.** The opt-in Claude provider setting `auth = "login"`
  uses the owner's Claude login and plan quota. Worker sessions are written into the owner's
  Claude history. The owner's global instructions, commands, and skills may also load in that
  worker; `subagent doctor` warns when it checks this provider.
- **DSH login uses the owner's DeepSeek account.** The opt-in DSH provider setting `auth = "login"`
  reads the owner's `.credentials.yaml` from `DSH_OWNER_HOME` or `~/.dsh`; worker sessions use an
  isolated `DSH_HOME`. Keep `max_agents = 1` unless concurrent runs on that account are intended.
- Workers edit the workspace you give them. The loop checkpoints work and protects detected test
  files, but review and tests cannot guarantee that every defect is found. Inspect important
  changes before relying on them.
