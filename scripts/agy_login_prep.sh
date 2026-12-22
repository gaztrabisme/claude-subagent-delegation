#!/usr/bin/env bash
# Prepare the per-lane login volume for the contained agy (Gemini) lane (v2.1 token copy).
#
#   scripts/agy_login_prep.sh [start] [VOLUME]   create the volume, start a throwaway login
#                                                container, print the ONE command the owner runs
#   scripts/agy_login_prep.sh inspect [VOLUME]   list file names and JSON key names (never values)
#   scripts/agy_login_prep.sh stop               remove the throwaway container (the volume stays)
#
# Run `stop` before any lane run: while the login container holds the volume read-write, no
# other container can attach it (read-only attachments by several lane runs do work together).
#
# The agent never runs the login. The owner runs the printed command in a terminal, opens the
# URL agy prints, and pastes the code back (agy 1.5.26 has no `login` subcommand: a prompt with
# no stored login starts the OAuth flow). agy then writes its login under HOME, which is the
# volume. Lane runs mount that volume read-only at /run/subagent-login and copy it into their
# tmpfs HOME (/tmp/agy-home), so the login container uses the same HOME path.
# To revoke: remove the grant in the Google account's third-party access page, then
# `container volume rm VOLUME`.
set -euo pipefail

ACTION="${1:-start}"
case "$ACTION" in start|inspect|stop) shift || true ;; *) ACTION=start ;; esac
VOLUME="${1:-subagent-login-gemini}"
NAME="subagent-agy-login"
IMAGE="subagent-agy:v1"
HOME_IN="/tmp/agy-home"

if ! [[ "$VOLUME" =~ ^subagent-login-[a-z0-9][a-z0-9-]{0,40}$ ]]; then
  echo "volume must match subagent-login-<name>" >&2; exit 2
fi

exists() { container inspect "$NAME" >/dev/null 2>&1; }

case "$ACTION" in
start)
  if ! container volume inspect "$VOLUME" >/dev/null 2>&1; then
    container volume create "$VOLUME" >/dev/null
  fi
  # A fresh ext4 volume is root-owned; the worker uid (1000) must own and alone read it.
  container run --rm --network none -u 0 --cap-drop ALL --cap-add CHOWN --cap-add FOWNER \
    -v "$VOLUME:/v" "$IMAGE" sh -c 'chown 1000:1000 /v && chmod 0700 /v' >/dev/null 2>&1
  if exists; then container rm -f "$NAME" >/dev/null 2>&1 || true; fi
  # Default network: the login needs Google. Read-only root, no capabilities, HOME on the volume.
  container run -d --name "$NAME" -u 1000 --read-only --cap-drop ALL --tmpfs /work \
    -e HOME="$HOME_IN" -e TERM=xterm-256color -w /work \
    -v "$VOLUME:$HOME_IN" "$IMAGE" sleep 3600 >/dev/null
  echo "Login container $NAME is up (stops itself after an hour). Run this ONE command:"
  echo
  echo "  container exec -it $NAME agy -p ok"
  echo
  echo "agy prints a Google sign-in URL and waits 60 seconds: open it, approve, and paste the"
  echo "code back. It then answers 'ok' (or reports quota) and exits; the login stays on the"
  echo "volume either way. Then tell the agent; it runs: $0 inspect $VOLUME"
  ;;
inspect)
  # Names only: file paths under HOME, and for JSON files their key paths. No value is printed.
  # A volume attached read-write to the login container cannot be attached anywhere else at
  # the same time (VZ "storage device attachment is invalid"), so read it through that
  # container while it runs; otherwise mount it read-only in a fresh, offline one.
  if container exec "$NAME" true >/dev/null 2>&1; then
    RUNNER=(container exec "$NAME" env ROOT="$HOME_IN")
  else
    RUNNER=(container run --rm --network none -u 1000 --read-only --cap-drop ALL
            -e ROOT=/v --mount "type=volume,source=$VOLUME,target=/v,readonly" "$IMAGE")
  fi
  "${RUNNER[@]}" python3 -I -c '
import json, os
root = os.environ["ROOT"]
def keys(obj, prefix=""):
    if isinstance(obj, dict):
        for k, v in obj.items():
            yield prefix + str(k) + " (" + type(v).__name__ + ")"
            yield from keys(v, prefix + str(k) + ".")
    elif isinstance(obj, list) and obj:
        yield from keys(obj[0], prefix + "[]")
for dirpath, dirs, files in os.walk(root):
    dirs.sort()
    for f in sorted(files):
        p = os.path.join(dirpath, f)
        rel = os.path.relpath(p, root)
        size = os.path.getsize(p)
        print(f"{rel}  ({size} bytes, mode {oct(os.stat(p).st_mode & 0o777)})")
        try:
            with open(p, "rb") as fh:
                data = json.loads(fh.read())
        except Exception:
            continue
        for k in keys(data):
            print("    " + k)
'
  ;;
stop)
  if exists; then container rm -f "$NAME" >/dev/null && echo "removed $NAME"; else echo "no $NAME"; fi
  ;;
esac
