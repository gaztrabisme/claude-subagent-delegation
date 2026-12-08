# P4b SPEC: container env roles, harness table, per-provider worker image

Source: wiki/status/p4/DESIGN.md sections 2 ("Shared plumbing") and 3 (P4b). Writer: Claude Opus,
2026-12-08. These tests are locked once committed; the builder may not edit them. Change only through a
test change request. All tests are offline: the fake `container` CLI (tests/fakes/fake_container) and a
recording stub proxy stand in for the VM and the bridge. No real key is used.

## 1. Env roles in `vm.py`

- `vm.ENV_ROLES` is a mapping `role -> (base_url_name, token_name)` with exactly three entries:
  - `anthropic`: `ANTHROPIC_BASE_URL`, `ANTHROPIC_AUTH_TOKEN`
  - `gemini`: `GOOGLE_GEMINI_BASE_URL`, `GEMINI_API_KEY`
  - `deepseek`: `DEEPSEEK_BASE_URL`, `DEEPSEEK_API_KEY`
- `AppleContainerBackend.run(vm, argv, *, env=None, timeout=None, env_role="anthropic")`. `env_role` is
  keyword-only and defaults to `anthropic`, so every P2/P3 caller is unchanged.
- The chosen role adds exactly its two names to the worker container: the base-URL name gets
  `http://{vm.gateway}:{vm.proxy_port}` and the token name gets `vm.slot_token`. No other role's names
  appear. With an empty caller env the worker env is exactly those two names.
- `run` has no parameter through which a caller could supply a URL, token, key, base or route value.
- An unknown role (any value not a key of `ENV_ROLES`, including non-strings and case variants) raises
  `SpawnRefused` with reason `env_refused` before any worker container starts.
- `verify` adds no role variable.

## 2. Caller env refusal

- All six role names are in `vm._ROUTE_ENV` (the P2 proxy names stay there too).
- A caller env naming any of the six, in any letter case, is refused with `SpawnRefused("env_refused")`
  under every role, by both `run` and `verify`, before any container starts.

## 3. Harness table in `container_driver.py`

- `container_driver.Harness` is a dataclass with exactly these fields, in this order:
  `argv, env, route, env_role, parse_events, image`.
  - `argv(cfg, settings, prompt, model, *, resume=None, max_steps=None) -> list[str]`
  - `env(cfg, settings) -> dict[str, str]`
  - `route(cfg) -> bridge_proxy.Route`
  - `env_role: str`, a key of `vm.ENV_ROLES`
  - `parse_events(result: vm.RunResult) -> list[dict]`
  - `image(cfg, vm_config) -> str`, the worker image tag
- `container_driver.CONTAINER_DRIVERS` is exactly `{"claude", "antigravity", "dsh"}`.
- `container_driver.harness_for(cfg) -> Harness` selects by `cfg.driver` (never the lane name).
- **claude entry, pinned fully**: `argv is worker_argv`, `env is worker_env`, `route is worker_route`,
  `parse_events is parse_events`, `image is worker_image_tag`, `env_role == "anthropic"`. The functions
  are read from the module at call time, so a monkeypatch of `container_driver.worker_route` (as the
  locked tests/p3_bind_r7 does) reaches the harness. Its outputs equal the P3 argv, env and route.
- **antigravity and dsh entries (option chosen: the entries exist now)**: `harness_for` returns a
  `Harness` for both, with `env_role == "gemini"` (antigravity) and `"deepseek"` (dsh); every callable
  field is callable. Their argv, env, route, parse_events and image behaviour is NOT pinned here: P4c
  and P4d pin it in their own fresh test folders. Until then the builder may make those callables raise
  a clear error (for example `NotImplementedError("... lands in P4c")`). This option was chosen over
  "harness_for refuses them" because a locked refusal test would conflict with P4c/P4d by construction.
- Any other driver (for example codex) raises `ValueError` whose message names the driver.

## 4. Claude path byte-identical to P3

- Through `Registry` with the P3 lane fixture, the worker `container run` argv is exactly the list P3
  produces today (quotas, `--read-only`, `--cap-drop ALL`, `--tmpfs /tmp`, the volume, then
  `-e ANTHROPIC_BASE_URL`, `-e ANTHROPIC_AUTH_TOKEN`, `-e PATH`, `-e HOME`, `-e LANG`, `-e TERM` in that
  order, the image `subagent-claude:v1`, then the claude argv). The route is named `api` and the proxy
  caps are `PROXY_CAPS`.
- `backend.run(..., env_role="anthropic")` yields the same container argv as the default.
- The P2, P3 driver and P3 bind locked suites keep passing unchanged.

## 5. Config

- `isolation = "container"` loads for drivers claude, antigravity and dsh; codex and grok with it are a
  `ConfigError` whose message contains `isolation`. Host isolation still loads for antigravity and dsh.
- New provider key `worker_image`: a tagged local image (same rule as `verify_image`); a digest, id,
  empty, flag-like or non-string value is a `ConfigError` mentioning `worker_image`. It is kept as
  `cfg.extra["worker_image"]`, and absent from `extra` when not set.
- `container_driver.worker_image_tag(cfg, vm_config)` returns `worker_image`, else `vm_config.image_tag`.
- `worker_image` does not change the verify image: `verify_image_tag` still returns `verify_image`, else
  `vm_config.image_tag`.

## 6. Per-provider worker image in runs

- The worker container runs `harness.image(cfg, settings.vm)`; the verify container keeps the verify
  image.
- The worker image is gated by `check_image_tag` (lock entry, local presence, digest) before any slot
  resource exists. An image missing from `vm_images.lock`, a digest mismatch, or a missing image fails
  the run with the gate's reason (`image_unlocked`, `image_digest_mismatch`, `image_missing`), with no
  `network create`, `volume create`, `create`, `exec` or `run` call, no worker, no proxy and no file
  written back.

## 7. Dispatch through `harness_for`

- `runs._execute_container` calls `container_driver.harness_for(cfg)` exactly once per run (looked up on
  the module at call time so it can be patched) and takes argv, env, route, env_role, parse_events and
  image from the returned record. A fake harness proves it: its command runs in the worker container,
  its image is the worker image, its env plus its role's two names are exactly the worker env, its route
  is the only proxy route, and its parsed events become the run's result and usage.
- `run` is called with `env_role=harness.env_role`; a harness with an unknown role fails the run with
  `env_refused`, no worker starts, and the slot is destroyed.

## Public names the builder adds

`vm.ENV_ROLES`; `AppleContainerBackend.run(..., env_role="anthropic")`; four names added to
`vm._ROUTE_ENV`; `container_driver.Harness`, `container_driver.harness_for`,
`container_driver.CONTAINER_DRIVERS`, `container_driver.worker_image_tag`; provider key `worker_image`
in `config.py`.
