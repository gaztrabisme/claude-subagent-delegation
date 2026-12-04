# PIN-1: the MCP launcher runs the promoted pin, never the editable checkout (M-G, 2026-11-28; S183, audit A2)

`scripts/mcp_launcher.sh` is a POSIX sh script. A copy is installed by hand as the command the MCP client
starts for this server. It replaces the wrapper that execs `~/.local/bin/subagent-mcp`, the editable uv tool
install.

1. **Environment file, unchanged.**
   - If the file named by `SUBAGENT_ENV_FILE` (default `$HOME/.config/agent-capabilities/subagent.env`) is
     readable, it is sourced with `set -a`.
   - If not, one line goes to stderr and the launch continues.
   - Key values are never printed.
2. **Session root.** It is `$SUBAGENT_SESSION_ROOT` if that is set and non-empty, otherwise
   `$HOME/.subagent-mcp/sessions`. The pin is `<root>/served.json`, as written by `subagent promote`
   (`src/subagent/promote.py`). The fields are `commit`, `install_path` and `python`.
3. **Refuse unless the pin is valid.** The launcher exits with status 78 (EX_CONFIG) after one stderr line that
   starts `subagent-mcp launcher: refused:` and names the reason. It never execs anything else, and never falls back
   to `~/.local/bin/subagent-mcp` or to any other install. It refuses when:
   - `served.json` is missing, unreadable, not valid JSON, or not a JSON object;
   - `commit` is not exactly 40 lowercase hex characters;
   - `install_path`, after resolving symlinks, is not `<root>/installs/<commit>` after resolving symlinks. That
     covers a different directory, a `..` escape, and a symlink pointing elsewhere;
   - `python` is not `<install_path>/venv/bin/python`;
   - `<install_path>/venv/bin/subagent-mcp` is missing or not executable.
4. **Valid pin.** The launcher `exec`s `<install_path>/venv/bin/subagent-mcp`, passing every argument through
   unchanged. Arguments with spaces, quotes or a leading dash stay intact, in order. Before the exec it exports
   `SUBAGENT_SERVED_COMMIT=<commit>`, a marker the live check reads from the process environment.
5. **Offline and quiet.** No network, no git, and nothing written anywhere. On success, stdout carries nothing from
   the launcher itself, because stdout is the MCP stdio channel.

Tests drive the script with `sh` in subprocesses: a temporary HOME, a temporary session root, and a fake install
whose `venv/bin/subagent-mcp` is a stub that records its argv and `SUBAGENT_SERVED_COMMIT` into a file.
