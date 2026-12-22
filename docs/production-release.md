# Qualify and pin a release on macOS

This procedure is for the operator of an existing container installation. Use a trusted
checkout with a populated uv cache. Both clients must be signed in and use the same
operator-controlled copy of [the launcher](../scripts/mcp_launcher.sh). Its
`SUBAGENT_SESSION_ROOT` must match the owner config's `core.session_root`. The launcher
sources its trusted operator env file as shell code. Keep it outside worker write roots.

## Record the current pin

Set `launcher` to the absolute path registered in both clients. Run from the source root.

```sh
uv sync --offline --locked --group dev
previous="$(.venv/bin/python -c 'from subagent import config, promote; print(promote.served(config.load())["commit"])')"
.venv/bin/python scripts/check_served.py "$launcher" "$previous"
```

Keep the previous SHA, operator config, launcher, image lock and dependencies available
for rollback. The check starts a new process and calls MCP `list`. A stale or unexpected
commit fails the check.

## Build and qualify one candidate

Use a checkout of the exact commit. Local uncommitted edits are excluded by promotion.
Supply the trusted `vm_images.lock` at the checkout root. Run the offline suite, Ruff and
the installation's live container isolation checks before changing the pin.

```sh
candidate="$(git rev-parse HEAD)"
version="$(.venv/bin/python -c 'from subagent import __version__; print(__version__)')"
uv build --offline --wheel
wheel="dist/subagent-${version}-py3-none-any.whl"
shasum -a 256 "$wheel"
.venv/bin/python scripts/smoke_codex_deepseek.py --wheel "$wheel" --matrix --rehearse
.venv/bin/python scripts/smoke_codex_deepseek.py --wheel "$wheel" --matrix --live
```

The matrix requires the DeepSeek preset, a configured local `gpubox` Claude driver using
`strip_sampling` and zero local token charges, and the locked DSH, Claude and Python
verifier images. Ensure the local server is ready and no other job needs the same slots.
The harness reads the endpoint, model and context window from the owner's
`~/.config/subagent/config.toml`. By default it reads literal credential assignments from
`~/.config/agent-capabilities/subagent.env`. For a credential manager, add
`--server-launcher /absolute/path/to/helper` to both commands. This trusted helper receives
`KEY_NAME XDG_CONFIG_HOME COMMAND [ARGS...]`. It must set the supplied config directory,
make just the requested provider credential available, disable further credential imports
with `SUBAGENT_ENV_FILE=/dev/null`, and execute the command without printing credentials.
It runs only for the installed doctor and MCP server.

Rehearsal uses caller tokens for `list` only. The live matrix spends four caller sessions
and dispatches two DeepSeek and two local jobs. Each uses a fresh repository, linked
worktree and wheel install. Keep each printed directory's `proof.json`. Check the same
wheel, task and test hashes, one returned file, six failing baseline tests and six passing
checks on independent offline replay. Worker estimates exclude caller usage and hardware.

## Promote and verify

After qualification, drain active jobs. The commands below skip additional paid probes
because the live checks have just passed. Promotion exports the Git commit and installs
it into a new private environment before switching `served.json`. It does not install
the wheel from `dist` directly.

```sh
UV_OFFLINE=1 .venv/bin/subagent promote --no-probe "$candidate"
.venv/bin/python scripts/check_served.py "$launcher" "$candidate" --version "$version"
```

Reconnect existing MCP clients. Check that `list` reports the candidate as both
`served_status.running` and `served_status.served`, with `stale=false`.

## Roll back

Drain work, stop old server processes and restore the previous owner configuration if
needed. Re-promoting a prior SHA rebuilds its environment. Run the following from the
release checkout, then reconnect clients.

```sh
UV_OFFLINE=1 .venv/bin/subagent promote --no-probe "$previous"
.venv/bin/python scripts/check_served.py "$launcher" "$previous"
```
