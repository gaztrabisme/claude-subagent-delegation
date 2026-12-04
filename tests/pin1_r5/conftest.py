"""PIN-1 round 5 fixtures: sh and Python recorders for the validator and the pinned python."""

# ruff: noqa: F811
from __future__ import annotations

import os
import subprocess

from tests.pin1.conftest import LAUNCHER, Env, env, make_install  # noqa: F401
from tests.pin1_r4.conftest import INSERT, install_stubs  # noqa: F401

SH_TARGETS = ["LD_PRELOAD", "PYTHONPATH", "__PYVENV_LAUNCHER__", "LD_LIBRARY_PATH", "PYTHONHOME"]
ALL_TARGETS = SH_TARGETS + ["DYLD_INSERT_LIBRARIES"]

PIN_SH = """#!/bin/sh
[ "$1" = "-I" ] || exit 97
{
  printf 'RAN=1\\n'
  for a in "$@"; do printf 'ARG=%s\\n' "$a"; done
  printf 'COMMIT=%s\\n' "${SUBAGENT_SERVED_COMMIT-<unset>}"
  printf 'LD_PRELOAD=%s\\n' "${LD_PRELOAD-<unset>}"
  printf 'PYTHONPATH=%s\\n' "${PYTHONPATH-<unset>}"
  printf '__PYVENV_LAUNCHER__=%s\\n' "${__PYVENV_LAUNCHER__-<unset>}"
  printf 'LD_LIBRARY_PATH=%s\\n' "${LD_LIBRARY_PATH-<unset>}"
  printf 'PYTHONHOME=%s\\n' "${PYTHONHOME-<unset>}"
} > "$PIN1_RECORD"
exit 0
"""

VALIDATOR_SH = """#!/bin/sh
{
  printf 'RAN=1\\n'
  printf 'LD_PRELOAD=%s\\n' "${LD_PRELOAD-<unset>}"
  printf 'PYTHONPATH=%s\\n' "${PYTHONPATH-<unset>}"
  printf '__PYVENV_LAUNCHER__=%s\\n' "${__PYVENV_LAUNCHER__-<unset>}"
  printf 'LD_LIBRARY_PATH=%s\\n' "${LD_LIBRARY_PATH-<unset>}"
  printf 'PYTHONHOME=%s\\n' "${PYTHONHOME-<unset>}"
} > "$PIN1_VALIDATOR_RECORD"
exec /usr/bin/python3 "$@"
"""

ENTRY_MARK = """#!/bin/sh
echo ran > "$PIN1_ENTRY_RAN"
exit 0
"""


def _parse(path):
    out: dict[str, list[str]] = {}
    for line in path.read_text().splitlines():
        k, _, v = line.partition("=")
        out.setdefault(k, []).append(v)
    return out


def run_sh(env: Env, *args: str, envfile_text: str = "", caller: dict | None = None):
    """Run a copy of the launcher with sh recorders. Returns (proc, validator, pinned, entry_ran)."""
    install_stubs(env.root)
    inst = env.root / "installs" / env.commit / "venv" / "bin"
    (inst / "python").write_text(PIN_SH)
    (inst / "subagent-mcp").write_text(ENTRY_MARK)
    wrapper = env.tmp / "validator_wrapper.sh"
    wrapper.write_text(VALIDATOR_SH)
    wrapper.chmod(0o755)
    text = LAUNCHER.read_text()
    assert text.count("\nPY=/usr/bin/python3\n") == 1, "launcher must keep one line PY=/usr/bin/python3"
    copy = env.tmp / "launcher_observed.sh"
    copy.write_text(text.replace("\nPY=/usr/bin/python3\n", f"\nPY={wrapper}\n"))
    env.envfile.write_text("PIN1_FROM_ENVFILE=fromfile\n" + envfile_text)
    vrec = env.out / "validator.txt"
    marker = env.out / "entry_ran.txt"
    full = {
        "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
        "HOME": str(env.home),
        "PIN1_RECORD": str(env.record),
        "PIN1_VALIDATOR_RECORD": str(vrec),
        "PIN1_ENTRY_RAN": str(marker),
        "SUBAGENT_SESSION_ROOT": str(env.root),
    }
    full.update(dict(caller or {}))
    proc = subprocess.run(["sh", str(copy), *args], env=full, capture_output=True, text=True,
                          cwd=str(env.tmp), timeout=60)
    return (proc, _parse(vrec) if vrec.exists() else None,
            _parse(env.record) if env.record.exists() else None, marker.exists())
