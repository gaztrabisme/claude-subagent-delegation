"""PIN-1 r4: __PYVENV_LAUNCHER__ must not reach the validator or the pinned python.

Python itself consumes this variable at start-up, so these stubs are /bin/sh scripts, which see it as it was passed.
"""

# ruff: noqa: F811
from __future__ import annotations

import os
import subprocess

import pytest

from tests.pin1.conftest import LAUNCHER, env  # noqa: F401
from tests.pin1_r4.conftest import install_stubs

VALUE = "/evil/launcher"

PIN_SH = """#!/bin/sh
[ "$1" = "-I" ] || exit 97
{
  printf 'FIRST=%s\\n' "$1"
  printf 'PYVENV=%s\\n' "${__PYVENV_LAUNCHER__-<unset>}"
} > "$PIN1_RECORD"
exit 0
"""

VALIDATOR_SH = """#!/bin/sh
printf 'PYVENV=%s\\n' "${__PYVENV_LAUNCHER__-<unset>}" > "$PIN1_VALIDATOR_RECORD"
exec /usr/bin/python3 "$@"
"""


def _record(path):
    return dict(line.partition("=")[::2] for line in path.read_text().splitlines())


def _run(env, *, caller=False, envfile=False):
    py = env.root / "installs" / env.commit / "venv" / "bin" / "python"
    py.write_text(PIN_SH)
    py.chmod(0o755)
    wrapper = env.tmp / "validator_wrapper.sh"
    wrapper.write_text(VALIDATOR_SH)
    wrapper.chmod(0o755)
    text = LAUNCHER.read_text()
    assert text.count("\nPY=/usr/bin/python3\n") == 1, "launcher must keep one line PY=/usr/bin/python3"
    copy = env.tmp / "launcher_observed.sh"
    copy.write_text(text.replace("\nPY=/usr/bin/python3\n", f"\nPY={wrapper}\n"))
    lines = "PIN1_FROM_ENVFILE=fromfile\n"
    if envfile:
        lines += f"__PYVENV_LAUNCHER__={VALUE}\n"
    env.envfile.write_text(lines)
    vrec = env.out / "validator.txt"
    full = {
        "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
        "HOME": str(env.home),
        "PIN1_RECORD": str(env.record),
        "PIN1_VALIDATOR_RECORD": str(vrec),
        "SUBAGENT_SESSION_ROOT": str(env.root),
    }
    if caller:
        full["__PYVENV_LAUNCHER__"] = VALUE
    proc = subprocess.run(["sh", str(copy), "--x"], env=full, capture_output=True, text=True,
                          cwd=str(env.tmp), timeout=60)
    return proc, _record(vrec) if vrec.exists() else None, _record(env.record) if env.record.exists() else None


@pytest.fixture(autouse=True)
def _stubs(env):
    install_stubs(env.root)


def test_control_unset_variable_stays_unset(env):
    proc, validator, pinned = _run(env)
    assert proc.returncode == 0, proc.stderr
    assert pinned["FIRST"] == "-I"
    assert validator["PYVENV"] == "<unset>"
    assert pinned["PYVENV"] == "<unset>"


@pytest.mark.parametrize("source", ["envfile", "caller"])
def test_pyvenv_launcher_does_not_reach_validator_or_pinned_python(env, source):
    proc, validator, pinned = _run(env, caller=source == "caller", envfile=source == "envfile")
    assert proc.returncode == 0, proc.stderr
    assert pinned["FIRST"] == "-I"
    assert validator["PYVENV"] == "<unset>", "__PYVENV_LAUNCHER__ reached the validator python"
    assert pinned["PYVENV"] == "<unset>", "__PYVENV_LAUNCHER__ reached the pinned python"


def test_pyvenv_launcher_from_both_sources(env):
    proc, validator, pinned = _run(env, caller=True, envfile=True)
    assert proc.returncode == 0, proc.stderr
    assert validator["PYVENV"] == "<unset>"
    assert pinned["PYVENV"] == "<unset>"
