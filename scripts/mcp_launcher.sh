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

# Remove every PYTHON*, DYLD_*, LD_* variable and __PYVENV_LAUNCHER__ (CPython reads the
# last one even under -I). Names come from `export -p` (a builtin) in the dash form
# "export N=v" and the bash forms "declare -x N=v", "declare -rx N=v" (any flags).
# Lines whose name has characters outside [A-Za-z0-9_] are skipped: such names cannot
# be unset by name (some shells do import them from the parent environment; that gap
# is recorded in wiki/status/pin1/BUILD-r5-notes.md).
# Any target that cannot be unset, or remains afterwards, makes the launcher refuse.
scrub_names() {
  while IFS= read -r _l; do
    case $_l in
      export\ *) _l=${_l#export } ;;
      declare\ -*\ *) _l=${_l#declare -* } ;;
      *) continue ;;
    esac
    _n=${_l%%=*}
    case $_n in ''|*[!A-Za-z0-9_]*) continue ;; esac
    case $_n in
      PYTHON*|DYLD_*|LD_*|__PYVENV_LAUNCHER__) printf '%s\n' "$_n" ;;
    esac
  done
}

scrub_env() {
  IFS=' 	
'
  _names=$(export -p | scrub_names)
  while IFS= read -r _n; do
    [ -n "$_n" ] || continue
    # A readonly variable makes `unset` fatal to a POSIX shell: probe in a subshell first.
    ( unset "$_n" ) 2>/dev/null || refuse "cannot remove environment variable $_n"
    unset "$_n" || refuse "cannot remove environment variable $_n"
  done <<EOF_NAMES
$_names
EOF_NAMES
  _names=$(export -p | scrub_names)
  [ -z "$_names" ] || refuse "an interpreter or loader environment variable could not be removed"
  unset _names _n _l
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

scrub_env

# 2. Session root and pin.
ROOT="${SUBAGENT_SESSION_ROOT:-$HOME/.subagent/sessions}"

# System Python only, never looked up on PATH and never the pinned venv's.
PY=/usr/bin/python3
[ -x "$PY" ] || refuse "no /usr/bin/python3 to validate the pin"

# 3. Validate. Prints "OK", the commit and the entry point on success;
# otherwise prints the reason and exits 1.
CHECK='
import json, os, re, sys
def bad(msg):
    print(msg); sys.exit(1)
def nl(x):
    return "\n" in x or "\r" in x
if nl(sys.argv[1]):
    bad("session root contains a newline or carriage return")
root = os.path.realpath(sys.argv[1])
if nl(root):
    bad("session root contains a newline or carriage return")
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
if nl(ip) or nl(os.path.realpath(ip)):
    bad("install_path contains a newline or carriage return")
want = os.path.join(root, "installs", commit)
if os.path.realpath(ip) != os.path.realpath(want) or os.path.realpath(want) != want:
    bad("install_path is not <root>/installs/<commit>")
if py != os.path.join(ip, "venv", "bin", "python"):
    bad("python is not <install_path>/venv/bin/python")
if not (os.path.isfile(py) and os.access(py, os.X_OK)):
    bad("pinned python venv/bin/python missing or not executable")
ep = os.path.join(os.path.realpath(ip), "venv", "bin", "subagent-mcp")
if os.path.islink(ep) or os.path.realpath(ep) != ep:
    bad("entry point venv/bin/subagent-mcp is a symlink or resolves elsewhere")
if not (os.path.isfile(ep) and os.access(ep, os.X_OK)):
    bad("entry point venv/bin/subagent-mcp missing or not executable")
if nl(ep):
    bad("entry point path contains a newline or carriage return")
print("OK"); print(commit); print(ep); print(os.path.join(os.path.realpath(ip), "venv", "bin", "python"))
'
OUT=$("$PY" -I -c "$CHECK" "$ROOT" 2>/dev/null) || {
  # Shell builtins only below: nothing here is looked up on PATH.
  R=""
  IFS= read -r R <<EOF_OUT || :
$OUT
EOF_OUT
  [ -n "$R" ] || R="pin validation failed"
  refuse "$R"
}
L1=""; COMMIT=""; ENTRY=""; PINPY=""
{ IFS= read -r L1; IFS= read -r COMMIT; IFS= read -r ENTRY; IFS= read -r PINPY; } <<EOF_OUT || :
$OUT
EOF_OUT
[ "$L1" = "OK" ] || refuse "pin validation failed"
[ -n "$COMMIT" ] && [ -n "$ENTRY" ] && [ -n "$PINPY" ] || refuse "pin validation returned no entry point"

# 4. Run the pin.
SUBAGENT_SERVED_COMMIT="$COMMIT"
export SUBAGENT_SERVED_COMMIT
scrub_env
exec "$PINPY" -I "$ENTRY" "$@"
