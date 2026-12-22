# Connect a coding client

Install this project with `uv tool install .` from a checkout, then check that
the client can find `subagent-mcp` on its PATH. Run `subagent init` to create
the owner configuration. A [working provider and a registered linked worktree](codex-deepseek.md)
are needed for delegation. You can check MCP discovery before sending a task.

From the target project, use the command for your client.

| Client | Install | Registration | First check |
| --- | --- | --- | --- |
| Gemini CLI | `subagent install --for gemini` | `.gemini/settings.json` | `gemini mcp list` should report `subagent` connected |
| GitHub Copilot CLI | `subagent install --for copilot` | `.mcp.json` | `copilot mcp get subagent` should show an enabled local server using `subagent-mcp` |
| Other stdio clients | `subagent install --for generic` | `.mcp.json` only | Import the definition, initialize MCP, then call `tools/list` |

Inspect the generated files first. Both CLIs can skip workspace MCP servers
until you trust that project. Trust only the intended project through the
client's normal prompt, restart the client and approve tool use when prompted.
Copilot's `mcp list` and `mcp get` can check saved settings before sign-in.
Start an authenticated session and
ask the client to call the server's `list` tool to confirm a working connection.

## Generic clients

The generated JSON contains a single portable stdio definition.

```json
{
  "mcpServers": {
    "subagent": {"command": "subagent-mcp", "args": []}
  }
}
```

If the client uses another schema, copy the command and empty argument list
into its stdio settings. Choose the working directory and tool timeout in the
client. Use the executable's full path if the GUI has a different PATH.
The generic installer preserves other server entries and creates no prompt
files. Avoid putting key values in a registration. Supply the provider key
through the owner's environment or launcher.

## Verify the connection

Ask the client to call `subagent`'s `list` tool. Check the selected provider's
`setup_ready` for the target worktree. For a live test, request a small edit,
set `fallback="none"`, and specify a meaningful verification command. Inspect
`verified` and the returned files. To request an independent second opinion
see [Review a delivery](independent-review.md).
