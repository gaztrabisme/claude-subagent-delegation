#!/bin/sh
# subagent-mcp launcher (PIN-1; audit A2, S183).
#
# Runs the MCP server from the promoted, pinned install named by
# <session root>/served.json (written by `subagent promote`), never from the
# editable checkout or ~/.local/bin/subagent-mcp. It refuses (exit 78, one
# stderr line, nothing on stdout) unless the pin is valid, and has no fallback.
# Stdout is the MCP stdio channel, so this script prints nothing to it.
# Offline: no network, no git, writes nothing.

refuse() {
  printf 'subagent-mcp launcher: refused: %s\n' "$1" >&2
  exit 78
}

# 1. Environment file (values are never printed).
ENV_FILE="${SUBAGENT_ENV_FILE:-$HOME/.config/agent-capabilities/subagent.env}"
if [ -r "$ENV_FILE" ] && [ -f "$ENV_FILE" ]; then
  set -a
  # shellcheck disable=SC1090
  . "$ENV_FILE"
  set +a
else
  printf 'subagent-mcp launcher: warning: environment file not readable, continuing without it\n' >&2
fi

# 2. Session root and pin.
ROOT="${SUBAGENT_SESSION_ROOT:-$HOME/.subagent-mcp/sessions}"

# System Python only, never the pinned venv's.
if [ -x /usr/bin/python3 ]; then
  PY=/usr/bin/python3
else
  PY=$(command -v python3 2>/dev/null) || refuse "no system python3 to validate the pin"
fi

# 3. Validate. Prints "OK", the commit and the entry point on success;
# otherwise prints the reason and exits 1.
CHECK='
import json, os, re, sys
root = os.path.realpath(sys.argv[1])
def bad(msg):
    print(msg); sys.exit(1)
served = os.path.join(root, "served.json")
try:
    with open(served, encoding="utf-8") as f:
        data = json.load(f)
except Exception as e:
    bad("served.json missing, unreadable or invalid (%s)" % type(e).__name__)
if not isinstance(data, dict):
    bad("served.json is not a JSON object")
commit = data.get("commit")
if not isinstance(commit, str) or not re.fullmatch(r"[0-9a-f]{40}", commit):
    bad("commit is not 40 lowercase hex characters")
ip = data.get("install_path")
py = data.get("python")
if not isinstance(ip, str) or not ip:
    bad("install_path missing or not a string")
if not isinstance(py, str) or not py:
    bad("python missing or not a string")
want = os.path.join(root, "installs", commit)
if os.path.realpath(ip) != os.path.realpath(want) or os.path.realpath(want) != want:
    bad("install_path is not <root>/installs/<commit>")
if py != os.path.join(ip, "venv", "bin", "python"):
    bad("python is not <install_path>/venv/bin/python")
ep = os.path.join(os.path.realpath(ip), "venv", "bin", "subagent-mcp")
if not (os.path.isfile(ep) and os.access(ep, os.X_OK)):
    bad("entry point venv/bin/subagent-mcp missing or not executable")
print("OK"); print(commit); print(ep)
'
OUT=$("$PY" -I -c "$CHECK" "$ROOT" 2>/dev/null) || refuse "$(printf '%s' "$OUT" | head -n 1)"
[ "$(printf '%s\n' "$OUT" | sed -n 1p)" = "OK" ] || refuse "pin validation failed"
COMMIT=$(printf '%s\n' "$OUT" | sed -n 2p)
ENTRY=$(printf '%s\n' "$OUT" | sed -n 3p)

# 4. Run the pin.
SUBAGENT_SERVED_COMMIT="$COMMIT"
export SUBAGENT_SERVED_COMMIT
exec "$ENTRY" "$@"
