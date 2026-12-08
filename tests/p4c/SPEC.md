# P4c SPEC: the agy (antigravity) container harness and image (EXPERIMENTAL)

Sources: wiki/status/p4/DESIGN.md sections 2 ("agy reviewer"), 3 (P4c), 4 and 5; wiki/status/p3b-agy/SPIKE.md;
decision S276 (no Gemini billing, free-tier Flash only, the contained agy path is marked experimental and not fully
matured, the VM is the boundary so agy runs without `--sandbox` and with `--dangerously-skip-permissions`).
Writer: Claude Opus, 2026-12-08. These tests are locked once committed; the builder may not edit them. Change only
through a test change request. All tests are offline: the P2 fake `container` CLI, the P3 stub slot proxy, the P4a
loopback upstream with the real BridgeProxy, and the IMG-1 fake build CLI stand in for the VM, the gateway, Google and
the image build. Nothing is downloaded. No real key is used; the upstream key is an obvious fake.

Fixtures in `fixtures/` are hand-written from the SPIKE shapes (see `fixtures/README.md`).

## 1. argv (`harness_for(cfg).argv`, driver `antigravity`)

- `argv(cfg, settings, prompt, model, *, resume=None, max_steps=None)` returns exactly
  `["subagent-agy", "-p", prompt, "--output-format", "stream-json", "--dangerously-skip-permissions", "--model", M]`
  where `M` is `model` when truthy, else `cfg.model`. With neither, `ValueError`.
- `subagent-agy` is the in-image entry script (section 6), never `cfg.binary` and never a host path.
- No `--sandbox*` and no `--effort*` token, whatever `effort` or `thinking` the provider sets (SPIKE section 6, S276).
- `resume` appends exactly `--conversation <id>` at the end; nothing else changes. `max_steps` changes nothing
  (agy has no turn cap flag).

## 2. env, role and image

- `env(cfg, settings)` is exactly `{PATH: "/usr/local/bin:/usr/bin:/bin", HOME: <under /tmp/>, LANG: "C.UTF-8",
  TERM: "dumb"}`. HOME starts with `/tmp/`, is longer than `/tmp/`, has no `..` segment (DESIGN: `/tmp/agy-home` on
  the tmpfs; the root stays read-only). The value does not depend on the host environment: no host HOME, PATH, LANG,
  key, base URL or proxy variable reaches it, and it names no role variable (the backend adds those).
- `env_role == "gemini"` (already pinned by P4b).
- `image(cfg, vm_config)` is `cfg.extra["worker_image"]` when set, else `"subagent-agy:v1"`, never the VM default
  image (which has no agy). `vm_build.IMAGES` has exactly one spec named `agy` with tag `subagent-agy:v1`,
  containerfile `Containerfile.agy` and `needs_canary is True` (the slot canary runs in the worker image).

## 3. Route (`harness_for(cfg).route`)

- A `bridge_proxy.Route` named `gemini`, `upstream_base == cfg.base_url`, `local == cfg.local`,
  `inject_headers == {"x-goog-api-key": <the key from cfg.api_key()>}` and nothing else injected.
- `allow` has exactly one entry: method POST, query keys exactly `{"alt"}`, and a path regex that (under the P4a
  matcher: method, `re.fullmatch`, query-subset) accepts `/v1beta/models/<model>:streamGenerateContent` for model ids
  such as `gemini-3.6-flash`, `gemini-3.1-pro-preview`, `gemini-4-neon`, and denies `:generateContent`, `:countTokens`,
  `GET /v1beta/models[...]`, `/v1/...`, `tunedModels`, nested or empty model segments, trailing segments, spaces,
  newlines, files and cachedContents, and any query key other than `alt`.
- `default_max_tokens` is a positive int (value not pinned).
- No key (`api_key()` empty) or no `base_url`: `ValueError`.
- Through the real BridgeProxy (P4a `make_proxy`, `api_key_header="x-goog-api-key"`): the spike request with the slot
  token in `x-goog-api-key` returns 200 and reaches the upstream with the path unchanged, `x-goog-api-key` equal to the
  real key only, no `Authorization`, and the slot token in no header. Other paths, `?key=`, and the real key presented
  as the token are 403 with nothing forwarded.

## 4. parse_events (`harness_for(cfg).parse_events(vm.RunResult)`)

- One translated event list per run, ending in exactly one `type: "result"` event. It reuses the host translator's
  output shapes (`providers.antigravity.Translator`): init becomes `system/init` with the conversation id; text deltas
  become assistant text blocks; ACTIVE tool steps become `tool_use` blocks with id `<conversation>:<step_index>`, the
  tool name and the parameters; DONE tool steps become `tool_result` blocks with the output and `is_error False`.
- Success (SPIKE 8b): `is_error False`, `subtype "success"`, `result "ok\n"`, usage
  `{input_tokens 9141, cache_read_input_tokens 0, output_tokens 1}`, `num_turns 1`, the conversation id.
- Usage is per run: two parses of the same stream report the same usage (no cumulative state between runs).
- A success stream with a non-zero exit is an error carrying the stderr text. A stream with no result event is an
  error result whatever the exit code. A timed-out run ends in an error result. Non-JSON and non-object lines are
  skipped.
- The 400 invalid-key stream (exit 3) is an error whose `error` contains `API key not valid`, usage zero, no text.
- The 429 quota stream (exit 3) is an error mentioning quota, and `ANTIGRAVITY_PROVIDER.refusal(cfg, events)` returns
  code `antigravity_quota`.
- The tool stream ends in success with text `Reviewed README.md.\n` and usage input 14800, cache 4000, output 132
  (output plus thinking), and never ends with `error_kind == "sandbox_bypass"`.

## 5. Dispatch through `Registry` (fake container, worker not executed, stub slot proxy)

- The worker container runs image `subagent-agy:v1` with exactly the section 1 argv (prompt as given), keeps
  `--read-only`, `--tmpfs`, `--cap-drop ALL` and the slot network.
- The worker env is exactly the section 2 env plus `GOOGLE_GEMINI_BASE_URL=http://10.77.1.1:8787` and
  `GEMINI_API_KEY=<slot token>`; no other role variable.
- The slot proxy is built with kwargs exactly `{**container_driver.PROXY_CAPS, "api_key_header": "x-goog-api-key"}`
  and the one `gemini` route holding the fake upstream key. A claude container lane still gets exactly `PROXY_CAPS`.
- The success stream completes the run with result text `ok` and usage 9141 in / 1 out. The error and quota streams
  fail the run with their message. The verify container keeps the verify image, `--network none` and no role variable.
- The fake upstream key appears in no `container` call, exec record, trace record, result text or error.
- The agy image missing from `vm_images.lock` fails the run with `image_unlocked` before any slot resource, worker or
  proxy exists. The host agy is never spawned.

## 6. Image files

- `images/Containerfile.agy`: a header comment marking it EXPERIMENTAL; `ARG`s exactly `BASE_IMAGE`, `AGY_VERSION`,
  `AGY_URL`, `AGY_SHA512`; `FROM ${BASE_IMAGE}`; accepted by `vm_build._check_containerfile`; no `install.sh`, no
  `agy install`, no pipe into a shell, no `ADD`. Exactly one `RUN` uses `AGY_URL`; it quotes `"${AGY_URL}"`, checks
  the tarball with `sha512sum -c` (or `--check`) against `"${AGY_SHA512}..."` before any `tar`, and has no `;` or `||`
  (every step `&&`-chained). Every variable in every `RUN` is double-quoted, and `${AGY_VERSION}` is used in a RUN.
  It copies `subagent-agy` and `subagent-canary` to `/usr/local/bin/`, installs `python3` (the canary needs it), bakes
  no role, key, token, secret or proxy variable into an `ENV`, ends with `USER 1000:1000` and `WORKDIR /workspace`.
- `images/subagent-agy`: executable, `#!/bin/sh`. Run with a fake `agy` on PATH and HOME pointing at a directory that
  does not exist yet, it creates `$HOME/.gemini/antigravity-cli/settings.json` as exactly `{"modelProvider":"gemini"}`
  (JSON-equal) with mode 0600, replacing any existing file and mode, leaves `GEMINI_API_KEY` as given, then runs
  `exec agy "$@"` with the arguments unchanged (exit code passed through). Without HOME it exits non-zero and never
  starts agy. It assigns no role or proxy variable and calls no curl, wget, nc or python.
- Neither file contains `--sandbox` or a host value (see section 9).
- `images/pins.toml` `[agy]`: `version` exact `X.Y.Z`; `url` exactly
  `https://storage.googleapis.com/antigravity-public/antigravity-cli/<version>-<digits>/linux-arm/cli_linux_arm64.tar.gz`
  (the glibc arm64 build the spike ran); `sha512` 128 lower-case hex. If the version is the spike's `1.5.26`, the url is
  the spike's and the sha512 starts `e4c21ab9` and ends `5ee5f0c7f4a` (the spike printed only those ends). The
  tests' stand-in checksum (`conftest.FIXTURE_SHA512`) must not be the committed pin. The base the agy spec uses is a
  digest-pinned `node:22-slim@sha256:...`.

## 7. Build (`subagent vm build-images`, IMG-1 fake build CLI)

- `--only agy` (CLI and `build_images(..., only="agy")`) builds exactly `subagent-agy:v1`; build args exactly
  `BASE_IMAGE` (the agy spec's `[base]` entry; `base_key` is `agy` or `claude`), `AGY_VERSION`, `AGY_URL`,
  `AGY_SHA512` from `[agy]`; the build context is exactly `Containerfile.agy`, `subagent-agy`, `subagent-canary`; no
  host secret in the CLI env; no pull. The new lock entry is merged into an existing lock.
- The default run (no `--only`) builds claude and verify-py only, with or without an `[agy]` table: agy is opt-in.
  (This keeps the locked IMG-1, IMG-1 r2 and IMG-2 build tests, which pin exactly two default images, unchanged.)
- Refused before any `container build`, with no lock written: no `[agy]` table or a missing key; a sha512 that is
  short, long, upper-case, prefixed, non-hex, a sha256, a number or has a space; a version that is not `X.Y.Z` or is a
  number; a url that is http, another host, another version than `version`, another platform or the musl build, has a
  query, a quote or a space, is the install.sh URL, or is a number; a base not in the local store; an `ARG` in
  `Containerfile.agy` with no pin. `build_images` raises `BuildError` for a bad pin.
- A build that fails (standing in for the in-image `sha512sum -c` mismatch) leaves an existing lock unchanged.

## 8. Config

- `isolation = "container"` with driver `antigravity` and no or empty `model` is a `ConfigError` mentioning `model`
  (the default pro model is refused on the free tier). A host antigravity lane without a model still loads.
- `examples/config.antigravity.toml` has at least one antigravity provider with `isolation = "container"`; each such
  lane has `experimental = true`, a Flash display-name model (`Gemini <n> Flash` with an optional `(Level)`),
  `base_url = "https://generativelanguage.googleapis.com"`, an upper-case `api_key_env`, no `api_key`, and
  `worker_image` absent or `subagent-agy:v1`. Its comments say experimental, say the path is not fully matured
  (`matur`), and mention Flash or the free tier. It loads, and its harness yields its model, the injected key and the
  agy image.

## 9. No host values (AGENTS rules 1 and 2)

`src/subagent/container_driver.py`, `images/Containerfile.agy`, `images/subagent-agy`, `images/pins.toml` and the
example contain none of `198.51.100.`, `192.0.2.`, `Tailscale`, `.omlx`, `AIza`, `/Users/`, `/home/<anything but
worker>`, and the sources do not name the test key variable. `container_driver.py` says the agy container path is
experimental and not mature (`experimental`, `matur`).

## Public names the builder adds or changes

- `container_driver.harness_for` antigravity entry: argv, env, route, parse_events and image functions (names free).
- `runs._execute_container` passes `api_key_header="x-goog-api-key"` to `backend.bridge_proxy` for the agy lane only
  (mechanism free: for example a role-to-header table in `container_driver`).
- `vm_build.IMAGES` entry `agy`; opt-in default selection; `[agy]` pin checks; extra context file `subagent-agy`.
- `cli.py`: `vm build-images --only agy`.
- `config.py`: model required for a contained antigravity lane.
- Files: `images/Containerfile.agy`, `images/subagent-agy` (mode 0755), `images/pins.toml` `[agy]` (and a `[base]`
  entry if `base_key = "agy"`), `examples/config.antigravity.toml`.

## Left open (not pinned)

- The fetch tool inside the build (curl from apt, or another) and how `AGY_VERSION` is checked in the RUN.
- Whether the in-stream `BypassSandbox` detector of the host translator stays on in the container (the stream drops
  the key, SPIKE section 6); only the ordinary tool stream must not end as `sandbox_bypass`.
- An agy tool step in state ERROR (`tool_info.error`): the host translator emits nothing for it today. If it is
  translated, it must be a `tool_result` with `is_error True`; a missing result is allowed.
- `default_max_tokens` value; the HOME directory name under `/tmp/`; `base_key` (`agy` or `claude`).
- Whether a bad `[agy]` pin also refuses the default (claude, verify-py) build.
- A runtime refusal of a contained agy lane without `experimental = true` (the host driver has one; P4b's locked
  fixture loads a contained agy lane without it, so it is not a load-time error). The doctor's experimental marking
  (S276) is outside P4c's files.
- The real `sha512` must come from Google's linux_arm64 manifest (or a hash of the spike's tarball); these tests check
  only its form and the spike's printed ends.
