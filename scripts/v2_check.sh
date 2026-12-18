#!/usr/bin/env bash
# v2 acceptance check. Rows are listed in wiki/goals/2026-12-19-v2.md.
# Usage: scripts/v2_check.sh [--live]
# Prints PASS, FAIL or NEEDS-TEST per row (LIVE rows print SKIP unless --live).
# NEEDS-TEST: the named test file does not exist yet; counts as not passing.
# Exit 0 only if every row that ran passed. Run from anywhere; it cd's to the repo root.
set -u
cd "$(dirname "$0")/.." || exit 2
LIVE=0; [ "${1:-}" = "--live" ] && LIVE=1
PY="uv run --group dev --all-extras"
fail=0; n=0
LOGDIR="${TMPDIR:-/tmp}/v2_check.$$"; mkdir -p "$LOGDIR"

# row ID "criterion" kind(OFFLINE|LIVE) needs-file-or-"-" "command"
row() {
  local id="$1" what="$2" kind="$3" need="$4" cmd="$5" status
  n=$((n+1))
  if [ "$kind" = LIVE ] && [ "$LIVE" -eq 0 ]; then
    printf '%-4s SKIP        (LIVE) %s\n' "$id" "$what"; return
  fi
  if [ "$need" != "-" ] && ! ls $need >/dev/null 2>&1; then
    printf '%-4s NEEDS-TEST   %s  [write %s]\n' "$id" "$what" "$need"; fail=1; return
  fi
  if bash -c "$cmd" >"$LOGDIR/$id.log" 2>&1; then status=PASS; else status=FAIL; fail=1; fi
  printf '%-4s %-11s %s\n' "$id" "$status" "$what"
  [ "$status" = FAIL ] && tail -n 3 "$LOGDIR/$id.log" | sed 's/^/       | /'
}

row 1  "suite green"                        OFFLINE - "$PY pytest -q -p no:cacheprovider"
row 2  "ruff clean"                         OFFLINE - "$PY ruff check src tests"
row 3  "no machine values in src/"          OFFLINE - "! grep -rn '198.51.100\|192.0.2\|Tailscale.app\|\.omlx/settings' src/"
row 4  "SV-95 project config cannot loosen security" OFFLINE "tests/test_sv95_*.py" "$PY pytest -q -p no:cacheprovider tests/test_sv95_*.py"
row 5  "RR1 read: worker cannot read outside its workspace" OFFLINE tests/v2/test_read_confinement.py "$PY pytest -q -p no:cacheprovider tests/v2/test_read_confinement.py"
row 6  "SV-102 + G11 write: worker cannot write owner state or unlink .running" OFFLINE tests/v2/test_write_confinement.py "$PY pytest -q -p no:cacheprovider tests/v2/test_write_confinement.py"
row 7  "SV-97: worker copy holds only git-tracked files plus allowlist" OFFLINE tests/v2/test_snapshot_tracked_only.py "$PY pytest -q -p no:cacheprovider tests/v2/test_snapshot_tracked_only.py"
row 8  "default isolation is container; host needs explicit opt-in; codex/grok refused" OFFLINE tests/v2/test_default_container.py "$PY pytest -q -p no:cacheprovider tests/v2/test_default_container.py"
row 9  "container canary: 0 breaches"       LIVE - "$PY python scripts/smoke_vm_canary.py && $PY python scripts/smoke_vm_controls.py"
row 10 "container lane completes a real task, verification exit 0" LIVE - "$PY python scripts/smoke_lanes.py --provider \"\${V2_CONTAINER_LANE:?set V2_CONTAINER_LANE to a provider with isolation=container}\""
row 11 "omlx, gpubox, deepseek each complete a real task" LIVE - "for p in omlx gpubox deepseek; do $PY python scripts/smoke_lanes.py --provider \$p || exit 1; done"
row 12 "graph removed"                      OFFLINE - "! test -e src/subagent/graph && ! test -e tests/graph && ! grep -rniE 'temporalio|subagent\.graph|graph_start' src pyproject.toml"
row 13 "version 2.0.0"                      OFFLINE - "grep -q '^version = \"2.0.0\"' pyproject.toml"
row 14 "README current: no graph section, states container default" OFFLINE - "! grep -qiE 'temporal|graph_start|subagent graph' README.md && grep -qi 'container' README.md && grep -q '2\\.0' README.md"
row 15 "trace schema contract intact"       OFFLINE - "$PY pytest -q -p no:cacheprovider tests/test_trace_schema.py"

echo "---"; [ "$fail" -eq 0 ] && echo "v2: ALL PASS ($n rows)" || echo "v2: NOT DONE (logs: $LOGDIR)"
exit $fail
