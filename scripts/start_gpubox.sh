#!/bin/sh
# Install a private copy in ~/.config/subagent/start.d/ before opting in.
# This command requests startup only. Admission polls the real provider endpoint.
set -eu
exec /usr/bin/ssh -T -o BatchMode=yes -o ConnectTimeout=4 -o StrictHostKeyChecking=yes \
    -o ForwardAgent=no -o ClearAllForwardings=yes gpubox@198.51.100.34 /bin/bash -s <<'REMOTE'
set -eu
cd "$HOME/projects/nemochonk-server"
# Join an in-progress start. The detached wrapper holds the directory lock
# through loading, but neither the model server nor its idle watcher inherits it.
exec 9< .
flock -n 9 || exit 0
listeners=$(ss -H -ltn 'sport = :8082')
if [ -n "$listeners" ]; then exit 0; fi
apps=$(nvidia-smi --query-compute-apps=pid --format=csv,noheader,nounits)
used=$(nvidia-smi --query-gpu=memory.used --format=csv,noheader,nounits)
if [[ -n "$apps" || ! "$used" =~ ^[0-9]+$ ]] || (( 10#$used >= 800 )); then
    exit 1
fi
nohup setsid /bin/bash -c './start.sh 9>&-; exit $?' </dev/null >/dev/null 2>&1 &
REMOTE
