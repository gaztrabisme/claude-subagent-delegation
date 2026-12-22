# Readiness for local container providers

Configure health checks in your user config outside all workspaces. The MCP
server checks the selected endpoint before allocating a container slot. An
unavailable endpoint returns a refused run with `health_failed`. The worker
doesn't run. The setup fields in `list` and `doctor --no-probe` describe local
configuration and cannot establish that the endpoint is live.

For a local llama.cpp provider named `local` with `local = true` and a fixed
`base_url`, add this block to `~/.config/subagent/config.toml`.

```toml
[providers.local.health]
kind = "llamacpp"
require_model = true
cold_load_seconds = 180
# Optional. Enable only after installing your own launcher.
# start_command = "~/.config/subagent/start.d/start-model"
```

The gate checks `/health`. With `require_model = true`, the provider must also
advertise the exact requested model ID in the OpenAI-compatible `/v1/models`
response. The server uses the provider's configured key for the catalog.
For oMLX, set `kind = "omlx"` and `url` to its authenticated `/api/status`
endpoint. A model can be available in the catalog without being loaded yet.
Allow time for loading within the requested run timeout.

## Optional on-demand startup

Use `start_command` only for a directly managed local llama.cpp server.
Install one executable in `~/.config/subagent/start.d/`. You must own the
directory and executable. Neither may be group- or world-writable or linked
through a symlink. Keep the launcher outside workspaces. Project configs
cannot supply this setting.

On dispatch, if the fixed endpoint doesn't answer, the server runs that
executable directly with no arguments, working directory `/`, and only
`HOME` and a system `PATH`. Have it check resource availability, serialize
concurrent requests, request startup in the background and exit zero within
10 seconds. Exit nonzero to refuse. The server polls for readiness within
`cold_load_seconds` and the run deadline. An HTTP error from a live listener
doesn't trigger a restart. For an existing wake proxy that responds with
`backend = "stopped"`, use the separate `warm = true` option.

A green health check proves reachability. Test a bounded task with
`fallback = "none"` and an independent verification command to check that the
model can actually do the work.
