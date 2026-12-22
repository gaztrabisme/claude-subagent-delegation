# P4d SPEC: the dsh (DeepSeek Harness) container harness and image (EXPERIMENTAL)

Sources: wiki/status/p4/DESIGN.md sections 1 (C1, C7, C10), 2 ("dsh reviewer"), 3 (P4d), 4 and 5;
wiki/status/p4/L-DSH0.md (dsh 0.2.2-rc.5 on node:24-slim in an Apple `container` VM: npm integrity, the Anthropic
Messages protocol with the key in `x-api-key`, env names, Landlock in the VM, the recorded headless command);
decision S276 (downloads of node:24-slim and the pinned `@deepseek-ai/dsh` approved for container use; inside the VM
the dsh guard is bypassed because the VM is the boundary). Pattern mirrored: tests/p4c.
Writer: Claude Opus, 2026-12-08. These tests are locked once committed; the builder may not edit them. Change only
through a test change request. All tests are offline: the P2 fake `container` CLI, the P3 stub slot proxy, the P4a
loopback upstream with the real BridgeProxy, the IMG-1 r2 fake build CLI and a fake `dsh` stand in for the VM, the
gateway, DeepSeek, the image build and dsh. Nothing is downloaded. No real key is used.

Fixtures in `fixtures/` are hand-written from the L-DSH0 shapes (see `fixtures/README.md`).

## 1. argv (`harness_for(cfg).argv`, driver `dsh`)

- `argv(cfg, settings, prompt, model, *, resume=None, max_steps=None)` returns exactly
  `["subagent-dsh", M, prompt]`, where `M` is `model` when truthy, else `cfg.model`. With neither, `ValueError`.
- `M` must fullmatch `[A-Za-z0-9][A-Za-z0-9._-]*` (it is written into a YAML patch inside the VM); anything else
  (quotes, spaces, a leading `-`, `$(...)`, backslash, newline, `;`, `:`, `#`, `/`) is `ValueError`.
- The prompt is one argument, unchanged, whatever it contains. `max_steps`, `effort` and `thinking` change nothing.
- `resume` is `ValueError`: dsh sessions live under `DSH_HOME` on the run's tmpfs, so a `--session-id` for a session
  that is not there must never silently start a fresh conversation (DESIGN: resume across fresh containers fails
  closed; L-DSH0 section 9.3).
- `subagent-dsh` is the in-image entry script (section 6), never `cfg.binary` or a host path. The argv carries no
  `--patch`, guard, login, credentials, approval or Seatbelt token and no host path (DESIGN: no guard or login patch,
  nonce or approval socket).

## 2. env, role, image and proxy options

- `env(cfg, settings)` is exactly `{PATH: "/usr/local/bin:/usr/bin:/bin", HOME: <under /tmp/>, DSH_HOME: <under /tmp/>,
  LANG: "C.UTF-8", TERM: "dumb"}`; both homes start with `/tmp/`, are longer than `/tmp/` and have no `..` segment
  (L-DSH0 sections 2 and 8). The value does not follow the host environment: no host HOME, PATH, DSH_HOME,
  DSH_OWNER_HOME, LANG, key, base URL, proxy or TMPDIR; no role name (the backend adds those), no `SUBAGENT_*` name
  (no guard hook, approval socket or nonce).
- `env_role == "deepseek"` (P4b pinned it); the backend adds `DEEPSEEK_BASE_URL` and `DEEPSEEK_API_KEY` (the slot
  token), the only names dsh reads (L-DSH0 section 5).
- `image(cfg, vm_config)` is `cfg.extra["worker_image"]` when set, else `"subagent-dsh:v1"`, never the VM default.
  `vm_build.IMAGES` has exactly one spec named `dsh`: tag `subagent-dsh:v1`, containerfile `Containerfile.dsh`,
  `needs_canary is True`, `default is False`.
- `container_driver.proxy_kwargs("deepseek") == {**PROXY_CAPS, "api_key_header": "x-api-key"}` (dsh sends its key in
  `x-api-key`, L-DSH0 section 3); `proxy_kwargs("anthropic") == PROXY_CAPS` and `proxy_kwargs("gemini")` keeps
  `x-goog-api-key`.

## 3. Route (`harness_for(cfg).route`)

- A `bridge_proxy.Route` named `deepseek`, `upstream_base == cfg.base_url` (the example uses
  `https://api.deepseek.com/anthropic`, dsh's own default), `local == cfg.local`,
  `inject_headers == {"x-api-key": <cfg.api_key()>}` and nothing else.
- `allow` has exactly one entry: method POST, no query keys, a regex that fullmatches `/v1/messages` and nothing
  else under the P4a matcher. Denied: GET, `?beta`, `?key`, `count_tokens`, `batches`, a trailing slash or suffix,
  `/v1/complete`, `/v1/models`, `/models`, `/v1/files`, `/anthropic/v1/messages`, OpenAI chat paths, `/`, a newline.
  (L-DSH0 section 8: do not allow `/v1/files` or `/models` unless L-dsh shows they are needed.)
- No key or no `base_url`: `ValueError`.
- Through the real BridgeProxy (P4a `make_proxy`, `api_key_header="x-api-key"`), with the lane's base URL carrying the
  `/anthropic` prefix on loopback: the probe-shaped request (`max_tokens` 256000, `thinking`, `output_config`,
  `tools`, `dsh_session_log`, `dsh_plugin_packages`) with the slot token in `x-api-key` returns 200, streams the SSE
  through unchanged, reaches the upstream at `/anthropic/v1/messages` with `x-api-key` equal to the real key only,
  `anthropic-version` passed, no `Authorization`, the slot token in no header and `max_tokens` unchanged. The proxy's
  `tokens_used` settles to the Anthropic sum (120 + 1 + 5). Other paths, `?key=`, the real key presented as the token,
  no token and a repeated token are 403 with nothing forwarded.

## 4. parse_events (`harness_for(cfg).parse_events(vm.RunResult)`)

- The host `providers.dsh.DshTranslator`, fresh per run, fed every JSON-object line of stdout (blank, non-JSON and
  non-object lines skipped), with no guard-readiness gate: no nonce line exists in an unpatched run (L-DSH0 section 7)
  and stderr without one does not fail the run. Then, unless the run timed out, the translator's
  `final_text_event()` (when it returns one), then exactly one `finish(exit_code, stderr)` result, last.
- For the success fixture the event list equals the host translator's `feed` output plus `finish(0, "")`: init with
  the session id; a `tool_use` block `Bash` id `toolu_1`; its `tool_result` with `is_error False`; text `ok`; one
  assistant usage event per step (120/6 and 80/4); result `success`, `result "ok"`, `num_turns 1`, usage
  `{input_tokens 200, output_tokens 10, cache_read_input_tokens 0, cache_creation_input_tokens 0,
  reasoning_output_tokens 0}`, no `usage_unreported`.
- Text that arrives only in the `final` event becomes an assistant text block and the result text.
- The 401 fixture (exit 1) is an error result containing `AUTH: Authentication Fails (sentinel)` with
  `usage_unreported` all five keys and no text; it equals the host translator's output, and `DSH_PROVIDER.refusal`
  classifies both the same way.
- A success stream with a non-zero exit, no `final` with exit 0, no output with exit 137, and a timed-out run (partial
  or complete stream) all end in an error result. Two parses share no state.

## 5. Dispatch through `Registry` (fake container, worker not executed, stub slot proxy)

- The worker container runs image `subagent-dsh:v1` with exactly `["subagent-dsh", <lane model>, <prompt>]`, keeps
  `--read-only`, `--tmpfs`, `--cap-drop ALL` and the slot network. The host dsh driver is never reached (no
  `DshProvider.spawn`, no guard bridge lookup).
- The worker env is exactly the section 2 env plus `DEEPSEEK_BASE_URL=http://10.77.1.1:8787` and
  `DEEPSEEK_API_KEY=<slot token>`; no other role name and no guard name.
- The slot proxy is built with kwargs exactly `{**PROXY_CAPS, "api_key_header": "x-api-key"}` and the one `deepseek`
  route holding the fake upstream key. A claude container lane still gets exactly `PROXY_CAPS`.
- The success stream completes the run with result `ok` and usage 200 in / 10 out. The 401 stream fails the run with
  its message. The verify container keeps the verify image, `--network none` and no role name.
- The fake upstream key appears in no `container` call, exec record, trace record, result text or error.
- The dsh image missing from `vm_images.lock` fails the run with `image_unlocked` before any slot resource, worker or
  proxy exists.

## 6. The entry script `images/subagent-dsh`

- Executable, `#!/bin/sh` (or `#!/usr/bin/env sh`), POSIX. Called as `subagent-dsh MODEL PROMPT`.
- With a fake `dsh` on PATH and `DSH_HOME` pointing at a directory that does not exist yet, it writes one model patch
  file under `DSH_HOME` (absolute path, inside it, no group or other permission bits) whose content is exactly one
  item `- id: agent-default-model` / `config:` / `provider: deepseek-official` / `model: <MODEL>` (bare or quoted; the
  host driver's `_model_patch` shape, which L-DSH0 section 6 proved), replaced on every run, then runs dsh with
  arguments exactly `--profile headless --patch <that file> --json --approval-policy never --permission-mode
  danger-full-access -` (the probe's recorded headless command without the guard and login patches and without
  `--session-id`, L-DSH0 sections 3, 4 and 8) and the PROMPT byte for byte on stdin; the prompt is never evaluated by
  the shell. dsh's exit code is passed through. `DEEPSEEK_API_KEY` and `DEEPSEEK_BASE_URL` reach dsh unchanged; the
  script sets no role, proxy, guard or `SUBAGENT_*` name.
- Without `DSH_HOME`, without both arguments, or with a MODEL outside `[A-Za-z0-9][A-Za-z0-9._-]*` (empty included),
  it exits non-zero and never starts dsh.
- Its text names no curl, wget, nc, python, node, npm or npx, no `dsh-guard`, `SUBAGENT_`, `login`, `credentials`,
  `deepseek-account`, `sandbox-exec` or `--session-id`; it names `deepseek-official` and `danger-full-access`.
- Run with the harness argv (section 1) minus its first word, it delivers the prompt to dsh's stdin unchanged.

## 7. Image files

- `images/Containerfile.dsh`: a header comment marking it EXPERIMENTAL; `ARG`s exactly `BASE_IMAGE`, `DSH_VERSION`,
  `DSH_INTEGRITY`; `FROM ${BASE_IMAGE}`; accepted by `vm_build._check_containerfile`; no `install.sh`, no pipe into a
  shell, no `ADD`, no `COPY --from`; no RUN uses curl, wget, `npm install|i|add|update|exec`, npx, yarn, pnpm,
  corepack or `--registry`. Exactly one RUN runs `npm ci`, with `--ignore-scripts` and no `;` or `||`. Some RUN at or
  before it uses `"${DSH_INTEGRITY}` (double-quoted), with no `;` or `||`. Every variable in every RUN is
  double-quoted, and `${DSH_VERSION}` is used in a RUN. It copies `dsh-package-lock.json` to a `package-lock.json`,
  `dsh-package.json` to a `/package.json`, and `subagent-dsh` and `subagent-canary` to `/usr/local/bin/`; installs
  `python3` (the canary needs it); puts dsh at `/usr/local/bin/dsh` or `/usr/bin/dsh` (the worker PATH); bakes no
  role, guard, key, token, secret, proxy, deepseek or DSH_HOME name into an `ENV`; names no `dsh-guard`,
  `SUBAGENT_DSH`, `credentials` or `deepseek-account`; ends with `USER 1000:1000` and `WORKDIR /workspace`.
- `images/pins.toml` `[dsh]` has exactly `version` (npm `X.Y.Z` with an optional dotted prerelease) and `integrity`
  (`sha512-` plus 86 base64 characters and `==`). For the probe's `0.2.2-rc.5` the integrity is exactly the probe's.
  `[base][<dsh spec base_key>]` is `node:24-slim@sha256:<64 hex>`, a key of its own (not claude's or verify-py's);
  claude's base stays node:22-slim.
- `images/dsh-package-lock.json` (npm lockfile v2 or v3): `packages["node_modules/@deepseek-ai/dsh"]` has the pinned
  version and integrity and `resolved` exactly `https://registry.npmjs.org/@deepseek-ai/dsh/-/dsh-<version>.tgz`;
  every other package entry is under `node_modules/`, not a link, resolved on `https://registry.npmjs.org/` and pinned
  by one sha512 integrity. The root depends on `@deepseek-ai/dsh` only. For `0.2.2-rc.5` its `packages` map is the
  probe's (canonical-JSON sha256 `ffda53fa...b381a2`, `conftest.PROBE_LOCK_PACKAGES_SHA256`).
- `images/dsh-package.json`: `dependencies` equal the lock root's, the spec is the version or `^` plus it, no
  `scripts`, `devDependencies`, `optionalDependencies` or `overrides`.
- None of `Containerfile.dsh`, `subagent-dsh`, `dsh-package.json`, `dsh-package-lock.json`, `pins.toml` holds a host
  value (section 10).

## 8. Build (`subagent vm build-images`, IMG-1 r2 fake build CLI)

- `--only dsh` (CLI choice and `build_images(..., only="dsh")`) builds exactly `subagent-dsh:v1` with build args
  exactly `BASE_IMAGE` (the dsh spec's `[base]` entry), `DSH_VERSION` and `DSH_INTEGRITY` from `[dsh]`; the build
  context is exactly `Containerfile.dsh`, `subagent-dsh`, `subagent-canary`, `dsh-package.json`,
  `dsh-package-lock.json`; no host secret in the CLI env; no pull; the new lock entry is merged into an existing lock.
- The default run (no `--only`) builds claude and verify-py only, with or without `[dsh]`, the node:24 base or the
  lockfile. `--only agy` needs no `[dsh]` and ignores a broken dsh lockfile.
- Refused before any `container build`, with no lock written (`BuildError` from `build_images`): no `[dsh]` table, a
  missing key, no `[base]` dsh entry; a version that is short, a range, a tag, has a shell character, a leading `-`, a
  space, a newline, an empty prerelease, or is a number; an integrity that is sha1, sha256, hex, unprefixed, short,
  upper-case-prefixed, has a space, is two values or a number; a base not in the local store or not digest-pinned; an
  `ARG` in `Containerfile.dsh` with no pin; a lockfile whose dsh entry differs in version, integrity or `resolved`, or
  is missing; a locked package that is http, another or look-alike host, git, `file:`, without `resolved`, without or
  with a sha1 integrity, or a link; a lock root with another dependency; a lockfile or package.json that is missing,
  not JSON or not an object; a package.json with another spec, another dependency or `scripts`. An exact-version
  package.json that matches the lock root is accepted.
- A build that fails (standing in for an integrity mismatch inside the build) leaves an existing lock unchanged.

## 9. Config

- `isolation = "container"` with driver `dsh` and no, empty or blank `model` is a `ConfigError` mentioning `model`. A
  host dsh lane without a model still loads.
- `isolation = "container"` with driver `dsh` and `auth = "login"` is a `ConfigError` mentioning `login` (C10, RR-01).
  A host dsh login lane still loads.

## 10. The example and host values

- `examples/config.dsh.toml` keeps its host API-key and login lanes and gains at least one dsh provider with
  `isolation = "container"`; each such lane has `experimental = true`, a `deepseek-*` model,
  `base_url = "https://api.deepseek.com/anthropic"`, an upper-case `api_key_env`, no `api_key`, no `auth`, and
  `worker_image` absent or `subagent-dsh:v1`. Its comments say experimental and name `--only dsh`. It loads, and its
  harness yields `["subagent-dsh", <model>, "x"]`, the `deepseek` route with the injected `x-api-key`, the dsh image
  and role `deepseek`. (Locked older tests also read this file: the first dsh provider stays an API-key lane naming
  `DEEPSEEK_API_KEY`, the default provider stays dsh, and every non-local provider keeps a network allowlist.)
- `src/subagent/container_driver.py`, `images/Containerfile.dsh`, `images/subagent-dsh`, `images/pins.toml` and the
  example contain none of `198.51.100.`, `192.0.2.`, `Tailscale`, `.omlx`, `/Users/`, `/home/<anything but worker>`, no
  `sk-` key shape, and the sources do not name the test key variable.

## Public names the builder adds or changes

- `container_driver.harness_for` dsh entry: argv, env, route, parse_events and image functions (names free); the
  `deepseek` entry in the role-to-proxy options behind `proxy_kwargs`.
- `vm_build.IMAGES` entry `dsh` (`default=False`, `needs_canary=True`, extra context files `subagent-dsh`,
  `dsh-package.json`, `dsh-package-lock.json`); `[dsh]` pin checks; the host-side lockfile and package.json checks.
- `cli.py`: `vm build-images --only dsh`.
- `config.py`: a contained dsh lane needs a model and refuses `auth = "login"`.
- Files: `images/Containerfile.dsh`, `images/subagent-dsh` (mode 0755), `images/dsh-package.json`,
  `images/dsh-package-lock.json` (the probe's `package.json` and `package-lock.json`, carried over), `images/pins.toml`
  `[dsh]` and `[base] dsh`, `examples/config.dsh.toml`.

## Left open (not pinned)

- Whether api.deepseek.com accepts the request through the bridge (200 with `x-api-key`, the `dsh_session_log` and
  `dsh_plugin_packages` fields, `thinking`, `output_config`): L-dsh, after this package (L-DSH0 section 9).
- Whether dsh needs `count_tokens`, `/models` or `/v1/files` in real runs; they are denied until L-dsh shows a need.
- Stripping `dsh_session_log` and `dsh_plugin_packages` in the bridge (they carry `/workspace` and session events to
  DeepSeek by dsh's design).
- `--permission-mode danger-full-access` (pinned, as recorded and as dsh.py passes; S276 makes the VM the boundary)
  versus `workspace-write`, which L-DSH0 showed also works as a second layer. A switch needs a TCR.
- The HOME and DSH_HOME directory names under `/tmp/`; the patch and prompt file names under DSH_HOME; whether the
  prompt reaches stdin by a pipe or a file; how the in-build RUN checks `DSH_INTEGRITY` against the lockfile.
- `default_max_tokens` on the route (dsh always sends `max_tokens`).
- Whether the tmpfs `noexec` flag breaks dsh's profile bootstrap, and whether `npm ci` from the probe's lockfile
  installs cleanly on the pinned base: the live image build and L-dsh.
- Auth classification: the host `DshTranslator` classes `AUTH: Authentication Fails (...)` as `cli_error`, not
  `auth`, and `DSH_PROVIDER.refusal` returns no `dsh_auth` for it (`AUTH_WORDS` has "authentication failed", not
  "fails"). The container lane matches the host here; fixing it is outside P4d's files.
- `--session-id` resume with a state volume (refused here).
