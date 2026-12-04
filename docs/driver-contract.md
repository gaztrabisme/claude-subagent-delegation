# Driver contract

Reader: a developer who wants to add a new harness (driver) to `subagent` and
has never seen the code.

Unless noted otherwise, source paths are relative to `src/subagent/`. The
worked example throughout is the smallest existing driver, `providers/grok.py`.

## 1. What a driver is, and when you need one

A **provider** is one configured worker backend: a command-line coding agent
pointed at a model endpoint. The config block `[providers.<name>]` parses into
a `ProviderConfig` (`config.py:_provider`); the **driver** is the object that
turns it into a child process (`providers/base.py`, module docstring).

The run loop (`runs.py`, class `Agent`) knows one event format only: Claude
stream-json. A driver's whole job is to start the vendor's CLI and hand the
loop events in that format.

You need a new driver only when the vendor ships its own harness with a
different protocol. Five exist today (`providers/base.py:DRIVERS`):

| driver | harness | events |
|---|---|---|
| `claude` | Claude Code CLI | stream-json, native |
| `codex` | Codex CLI | JSONL, translated |
| `dsh` | DeepSeek Harness | headless JSON, translated |
| `grok` | Grok CLI | streaming-messages-json, native (byte-compatible with Claude's) |
| `antigravity` | Antigravity CLI (`agy`) | stream-json, translated |

Everything else runs through the `claude` driver: any backend that speaks the
Anthropic wire protocol (z.ai, DeepSeek, llama.cpp, vLLM, oMLX) needs only a
new config block, not code (`providers/claude.py` module docstring; see
`examples/config.glm.toml`).

Each driver module exports exactly one provider instance (`GROK_PROVIDER`).
`providers/__init__.py:for_driver` imports the module on first use, caches the
instance, and raises `KeyError` for an unknown name. The config parser rejects
a `driver =` value that is not in `DRIVERS`, so a new driver also needs a
`DRIVER_<NAME>` constant and a `DRIVERS` entry in `providers/base.py`.

## 2. The `Provider` protocol

`providers/base.py:Provider` is the protocol. One instance per driver, shared
by every agent. Drivers are stateless; per-agent state (the CLI's config
directory, the session id) lives in a `Session` (`providers/base.py:Session`)
that `boot` returns and later turns pass back in.

### Attributes

- **`name: str`** — the driver name, the `DRIVER_<NAME>` constant. Recorded on
  every run (`runs.py:Agent.submit`, field `driver`).
- **`needs_api_key: bool`** — whether a run fails when none of the provider's
  `api_key_envs` is set in this server's environment. Read at config load
  (`config.py:_driver_needs_key`) and again before each turn
  (`runs.py:Agent._execute`, finish reason `auth`). `claude` and `dsh` set it
  `True`; `codex`, `grok` and `antigravity` set it `False` because their CLIs
  own their login.
- **`prompt_on_stdin: bool`** — a declaration, not a switch. `True` for `codex`
  and `dsh`, `False` for the other three. Nothing under `src/` reads it: it
  appears only in the protocol and as a class attribute. What decides the real
  behaviour is the driver's own code — `argv`, and `Process._start(stdin=True)`
  in `events()` (`providers/codex.py:CodexProcess.events`). Set the flag alone
  and nothing changes.

### Methods

- **`guard(settings, cfg) -> str`** — a label for what stands between the
  child and the machine; recorded on the run and the trace
  (`runs.py:Agent.submit`). Labels in use: `"hook"` (claude, dsh),
  `"sandbox+hook"` / `"sandbox"` (codex, `providers/codex.py:CodexProvider.guard`),
  `"hook"` / `"sandbox"` (grok, chosen by `extra["hooks"]`,
  `providers/grok.py:GrokProvider.guard`), `"sandbox"` / `"none"`
  (antigravity, by platform, `providers/antigravity.py:AntigravityProvider.guard`).
- **`boot(settings, agent_id, cfg) -> (str | None, Session)`** — returns the
  reason this build cannot run the provider, or `None`, plus the `Session`.
  `runs.py:Agent._boot_driver` caches the answer by provider name, so it runs
  once per agent per provider, and `Agent._route` calls it again on every
  fallback hop. A `NotImplementedError` raised inside becomes that reason.
  Per-agent setup belongs here: claude writes the settings file that installs
  the guard hook and probes `<binary> --version`
  (`providers/claude.py:ClaudeProvider.boot`); codex writes the per-agent
  `CODEX_HOME` (`providers/codex.py:CodexProvider.boot`); grok only checks the
  binary is on PATH (`providers/grok.py:GrokProvider.boot`). Every driver other
  than `claude` must do that last check itself, in `boot`:
  `ProviderConfig.unavailable` returns `None` for a non-claude driver without
  looking at the binary (`providers/base.py:ProviderConfig.unavailable`).
- **`argv(cfg, settings, agent_id, prompt, cwd, session, model) -> list[str]`** —
  the command line for one turn. Called from the driver's own `spawn`. Resume
  rides on `session.session_id`: `--resume` (claude), `resume` (codex), `-r`
  (grok), `--conversation` (antigravity).
- **`env(settings, agent_id, cfg, session) -> dict[str, str]`** — the child's
  environment. The protocol names those four arguments; the shipped drivers
  also take `model: str | None = None`, and their `spawn` passes it
  (`providers/grok.py:GrokProvider.env`, `providers/claude.py`,
  `providers/codex.py`, `providers/antigravity.py`). dsh takes four. Add the
  fifth only if your CLI needs it. Start from the allowlist
  `config.py:Settings.base_child_env` and add only this provider's own key
  (`providers/grok.py:GrokProvider.env` adds `XAI_API_KEY`). See section 4.
- **`translator(session) -> Translator | None`** — the event translator, or
  `None` when the CLI already speaks stream-json (claude, grok). A
  `Translator` (`providers/base.py:Translator`) has one method,
  `feed(event) -> list[dict]`: one native event in, zero or more claude
  stream-json events out. The `Process` feeds it while reading the child's
  stdout, but usually not through this hook: dsh passes the translator in from
  `spawn`, while `CodexProcess.events` builds a `Translator()` directly and
  `AntigravityProcess` builds its own from the session. Neither codex nor
  antigravity calls the provider's `translator()`. The hook has two callers:
  `providers/dsh.py:DshProvider.spawn`, which passes the result to
  `DshProcess`, and `harness.py:_translator`, whose result
  `_verify_fixtures` feeds.
  See section 3.
- **`spawn(cfg, settings, agent_id, prompt, cwd, session, model) -> Process`** —
  called per turn by `runs.py:Agent._spawn`. Returns a `Process` subclass
  (`providers/base.py:Process`) whose `events()` lazily starts the child
  (`Process._start`) and yields event dicts. The base class supplies the shared
  parts: stderr draining, process-tree tracking, `kill()`. Do not start the
  child in the constructor, and do not freeze its fields: `_spawn` edits the
  returned process before anything reads it, updating `process.env` in place
  (the egress variables, `TMPDIR`, `CLAUDE_CODE_TMPDIR`) and replacing
  `process.argv` with the wrapped command line. Both must stay a mutable
  `dict` and a mutable `list`. `_spawn` type-checks each and skips the edit
  silently, so a `Process` that freezes them runs unwrapped.
- **`refusal(cfg, events) -> Refusal | None`** — called after a turn that did
  no work (`runs.py:Agent._route`). A `Refusal` (`router.py:Refusal`) is a
  code, a message and an optional reset time; the router then hops the run to
  another provider. claude and grok delegate straight to
  `router.classify_refusal`. dsh returns its own `Refusal("dsh_auth")` on an
  auth error, then calls `router.classify_refusal`, then looks for
  `ACCOUNT_QUOTA_EXCEEDED` (`providers/dsh.py:DshProvider.refusal`). codex reads
  the stamp its own translator put on the result event
  (`providers/codex.py:CodexProvider.refusal`), and antigravity does its own
  text matching, with an early `return None` for `FINISH_SANDBOX_BYPASS`
  (`providers/antigravity.py:AntigravityProvider.refusal`).

### Optional declarations

- **`known_event_types: frozenset[str]`** — the native event types the driver
  accepts. `harness.py:_verify_fixtures` fails a fixture event outside the set,
  and reports "`<driver>` declares no known_event_types" and skips the fixture
  when the set is missing. So it is optional only for a driver that is never
  harness-verified: claude, codex, grok and antigravity declare it, and dsh
  neither declares it nor has a fixture directory, so the verify step of
  section 6 fails for it.
- **`binary(cfg)`** — `cfg.binary` or the driver's default (all five drivers).
- **`secret_files(cfg)`** — owner credential files the guard must protect
  (`providers/codex.py:CodexProvider.secret_files`; read by
  `guard/classify.py`).
- Module-level **`sandbox_write_roots`** and **`sandbox_write_deny`** — the
  write roots and deny list of the server-built Seatbelt profile.
  `runs.py:Agent._spawn` imports your module and calls both for the drivers in
  `runs.py:_SERVER_WRAPPED_DRIVERS` (claude, antigravity).
- **`HookProvider`** (`providers/base.py`) — the opt-in extension for a
  service-backed driver. A driver that declares nothing keeps every default
  (`providers/base.py:capabilities`).
- **`ProviderCapabilities`** (`providers/base.py`) — eight booleans, all
  `False` by default: `run_context`, `native_outcome`, `native_verification`,
  `native_usage`, `cancel`, `poll`, `transcript`, `unbracketed_tools`. Set only
  what the driver really does. `unbracketed_tools` is the one that changes run
  behaviour: codex reports a command only when it completes, so the working-run
  idle watchdog skips a driver that sets it and lets `run_timeout` bound it.

### Per-driver tables

A new driver is more than a module. Beside `DRIVERS` and `for_driver`
(section 1), these are keyed by driver name and each one needs your entry:

| entry | what it decides |
|---|---|
| `runs.py:_PROFILE_DRIVERS` | `_spawn` starts the egress proxy |
| `runs.py:_SERVER_WRAPPED_DRIVERS` | `_spawn` builds the Seatbelt profile (macOS) and wraps your argv |
| `providers/base.py:HOOK_GUARD_DRIVERS` | the hook-guard set, and so the off-macOS refusal |
| `cli.py:DRIVER_BINARY` | the default binary `doctor` probes; a name missing from it falls back to the driver name |
| `sandbox.OS_SANDBOX_DRIVERS` | `doctor` reports an OS boundary for the driver |
| `providers/base.py:VENDOR_BY_DRIVER` | the vendor label, and so the refusal dialect |
| `config.py:Settings.guard_secret_env_names` | the key names the guard must never print; it adds one per driver (`ANTHROPIC_AUTH_TOKEN`, `XAI_API_KEY`), so add yours |

## 3. Event translation

Everything downstream — the meter, the trips, verification, review, the trace —
reads Claude stream-json dicts (`runs.py:Agent._ingest`). Three shapes matter:

1. **`system/init`** — `{"type": "system", "subtype": "init", "session_id": ...}`.
   `_ingest` takes `session_id` from any event and remembers it, so the next
   turn resumes the conversation.
2. **`assistant`** — `{"type": "assistant", "session_id": ..., "message":
   {"content": [...]}}`, where content blocks are `{"type": "text", "text":
   ...}` and `{"type": "tool_use", "name": ..., "input": ...}`. The meter
   counts tokens from `message.usage`, using the keys `input_tokens`,
   `output_tokens`, `cache_read_input_tokens`,
   `cache_creation_input_tokens` and `reasoning_output_tokens`
   (`runs.py:Usage.add`).
3. **`result`** — the one terminal event: `is_error`, the answer in `result`
   or the failure in `error`, a `session_id`, and `usage`. The run loop takes
   the last `result` to decide the outcome; `error_kind: "rate_limited"` makes
   the turn retryable (`runs.py:Agent._collect`).

When the CLI already prints this format — claude with `--output-format
stream-json`, grok with `--output-format streaming-messages-json` — the
translator is `None` and the child's lines pass through unchanged
(`providers/grok.py:GrokProcess.events`).

Otherwise the driver's `Process` translates inside `events()`. The codex
mapping is the reference (`providers/codex.py:Translator.feed`):
`thread.started` becomes `system/init` carrying the thread id;
`item.completed` becomes an `assistant` event (an `agent_message` a text
block, a command or file item a `tool_use`); `turn.completed` and
`turn.failed` become the terminal `result`. dsh and antigravity do the same
for their native events.

A driver must still produce a terminal `result` when the CLI dies before
writing one. claude classifies the exit code and synthesizes the event
(`providers/claude.py:exit_event`, `classify_exit`); grok builds one from the
stderr tail (`providers/grok.py:GrokProcess.events`); codex's translator has a
`failure()` for the no-terminal-event case
(`providers/codex.py:CodexProcess.events`).

## 4. Safety rules

### The guard and the OS boundary (RR-17)

The PreToolUse guard hook asks this server's supervisor about every worker
tool call (`config.py:Settings.hooks_config`,
`config.py:Settings.guard_hook_command`). Its weak point is RR-17: without the
server's macOS Seatbelt profile, a same-uid worker that can read the approval
key could replace the approval socket and approve its own calls.

`providers/base.py:HOOK_GUARD_DRIVERS` names the drivers whose guard is the
hook plus the socket: `claude`, `codex`, `dsh`.
`providers/base.py:os_boundary_refusal` returns the refusal text for one of
them on any platform that is not macOS. Every hook-guard driver must surface
that text before starting: claude, codex and dsh each check it in `boot` and
again in `spawn` (`providers/dsh.py:DshProvider.boot`,
`DshProvider.spawn`), and `runs.py:Agent._spawn` raises it for any driver. A
driver whose boundary is the server profile instead of a hook (antigravity)
must refuse to start off macOS too, both in `boot`
(`providers/antigravity.py:AntigravityProvider.boot`) and in `_spawn`.

### The child environment allowlist

Workers never inherit the parent's credentials (AGENTS.md rule 4).
`config.py:Settings.base_child_env` keeps only `PATH`, `HOME`, `LANG`, `TERM`,
`TMPDIR`, `LC_*` variables and `[core].child_env_passthrough`, and rejects any
name containing `KEY`, `TOKEN`, `SECRET` or `PASSWORD`. A driver's `env()`
must start from it and add only what its own CLI needs
(`providers/codex.py:codex_env`, `providers/grok.py:GrokProvider.env`).

### Keys

A provider names its key with `api_key_env` in the config; the tool reads the
variable at run time (`providers/base.py:ProviderConfig.api_key`). The value
is never stored — not in a config, a test, a fixture or a log (AGENTS.md rule
1). `api_key_default` exists only for a backend that needs a bearer token but
has no secret: a local llama.cpp accepts any token
(`providers/base.py:ProviderConfig.api_key_default`).

## 5. Checklist

From AGENTS.md rule 7:

1. **A module in `providers/`** implementing the `Provider` protocol, with a
   translator to Claude's stream-json event format. Add the `DRIVER_<NAME>`
   constant and the `DRIVERS` entry in `providers/base.py`; the config parser
   rejects a driver it is not listed in (`config.py:_provider`). Then add the
   entry in every per-driver table listed in section 2.
2. **Registration in `for_driver`** (`providers/__init__.py:for_driver`): map
   the new name to your module's provider instance.
3. **An `examples/config.<name>.toml`**: one working config per provider kind;
   the only place machine-specific values are allowed.
   `examples/config.antigravity.toml` is the smallest;
   `examples/config.dsh.toml` shows `api_key_env` and `experimental = true`.
4. **A fake CLI under `tests/fakes/`**: a script driven by environment
   variables that replays a native event stream on stdout, so a test can
   assert on the events. `fake_claude.py` runs a scripted scenario and records
   nothing; `fake_agy.py` records its argv to `FAKE_AGY_RECORD`;
   `fake_dsh.py` records argv, stdin and a chosen set of env keys to
   `FAKE_DSH_RECORD`. Record what your test needs.
5. **Tests on fixtures**: captured native event streams under
   `tests/fixtures/<driver>/`, translated and asserted offline
   (`tests/test_providers_antigravity.py` is the pattern).
6. **`experimental = true`** in the example config until the driver has run
   for real.

## 6. How to check a new driver

1. **`uv run subagent doctor`** — checks each configured provider against this
   machine: the binary on PATH, the OS-boundary refusal, the health gate, and
   whether the key variables are set (`cli.py:_doctor_row`). `--provider NAME`
   narrows it to one provider; `--prompt` runs one cheap turn through the
   real driver.
2. **The fake-CLI tests** — `uv run pytest -q`, fully offline (AGENTS.md rule
   6). Point the provider's `binary` at your fake under `tests/fakes/` and
   assert on the events and the recorded argv
   (`tests/test_providers_antigravity.py:test_fake_agy_replays_a_fixture`).
   `uv run subagent harness verify <lane>` runs your translator against the
   conformance fixtures (`harness.py:verify`, `harness.py:_verify_fixtures`):
   `tests/fixtures/conformance/<driver>/<name>.jsonl`, one native event per
   line, plus `<name>.expected.json`, a JSON array of the claude stream-json
   events the translator should produce. `_missing_expected` wants each
   expected event at its own index, matching key by key (extra keys in the
   actual event are fine), and reports drift if the actual list is longer.
   A driver with no fixture directory, or no `known_event_types`, fails here.
3. **One real run** — with the key exported, run `subagent doctor --prompt`,
   then delegate one small task and read the run. Keep `experimental = true`
   until this has happened (AGENTS.md rule 7).