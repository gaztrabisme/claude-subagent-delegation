"""PIN-1 round 4 fixtures: Python recording stubs for the pinned python and for the validator python."""

# ruff: noqa: F811
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

from tests.pin1.conftest import COMMIT, LAUNCHER, Env, env, make_install, pin_for  # noqa: F401

SHEBANG = f"#!{sys.executable} -I\n"

PIN_PY = SHEBANG + """import json, os, sys
with open(os.environ["PIN1_RECORD"], "w") as f:
    json.dump({"argv": sys.argv, "env": dict(os.environ)}, f)
"""

ENTRY = "#!/bin/sh\nexit 0\n"

VALIDATOR = SHEBANG + """import json, os, sys
with open(os.environ["PIN1_VALIDATOR_RECORD"], "w") as f:
    json.dump(dict(os.environ), f)
os.execv("/usr/bin/python3", ["/usr/bin/python3"] + sys.argv[1:])
"""

INSERT = "/usr/lib/libSystem.B.dylib"  # exists on macOS and is harmless to insert

HOSTILE = {
    "PYTHONPATH": "/evil/path",
    "PYTHONHOME": "/evil/home",
    "PYTHONSTARTUP": "/evil/startup.py",
    "PYTHONUSERBASE": "/evil/userbase",
    "PYTHONSAFEPATH": "1",
    "PYTHONNOUSERSITE": "1",
    "PYTHONEXECUTABLE": "/evil/python",
    "PYTHONINSPECT": "1",
    "PYTHONWARNINGS": "error",
    "PYTHONDONTWRITEBYTECODE": "1",
    "DYLD_INSERT_LIBRARIES": INSERT if os.path.exists(INSERT) else "/evil/lib.dylib",
    "DYLD_LIBRARY_PATH": "/evil/dyld",
    "DYLD_FRAMEWORK_PATH": "/evil/fw",
    "DYLD_FALLBACK_LIBRARY_PATH": "/evil/fallback",
    "LD_PRELOAD": "/evil/preload.so",
    "LD_LIBRARY_PATH": "/evil/ld",
    "LD_AUDIT": "/evil/audit.so",
    "__PYVENV_LAUNCHER__": "/evil/launcher",
}

KEPT = {"MY_PYTHON_FLAG": "keep1", "LDFLAGS": "keep2", "PIN1_OTHER": "keep3"}


def install_stubs(root: Path, commit: str = COMMIT) -> Path:
    inst = make_install(root, commit)
    py = inst / "venv" / "bin" / "python"
    py.write_text(PIN_PY)
    py.chmod(0o755)
    ep = inst / "venv" / "bin" / "subagent-mcp"
    ep.write_text(ENTRY)
    ep.chmod(0o755)
    return inst


def observed_launcher(env: Env) -> Path:
    """A copy of the launcher whose validator interpreter is a recording wrapper."""
    text = LAUNCHER.read_text()
    assert text.count("\nPY=/usr/bin/python3\n") == 1, "launcher must keep one line PY=/usr/bin/python3"
    wrapper = env.tmp / "validator_wrapper.py"
    wrapper.write_text(VALIDATOR)
    wrapper.chmod(0o755)
    copy = env.tmp / "launcher_observed.sh"
    copy.write_text(text.replace("\nPY=/usr/bin/python3\n", f"\nPY={wrapper}\n"))
    return copy


def run_observed(env: Env, *args: str, caller: dict | None = None, envfile: dict | None = None):
    """Run the observed launcher. Returns (completed, validator_env, pinned_record)."""
    lines = ["PIN1_FROM_ENVFILE=fromfile\n"]
    lines += [f"{k}={v}\n" for k, v in (envfile or {}).items()]
    env.envfile.write_text("".join(lines))
    launcher = observed_launcher(env)
    vrec = env.out / "validator.json"
    full = {
        "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
        "HOME": str(env.home),
        "PIN1_RECORD": str(env.record),
        "PIN1_VALIDATOR_RECORD": str(vrec),
        "SUBAGENT_SESSION_ROOT": str(env.root),
    }
    full.update(dict(caller or {}))
    proc = subprocess.run(["sh", str(launcher), *args], env=full, capture_output=True, text=True,
                          cwd=str(env.tmp), timeout=60)
    validator = json.loads(vrec.read_text()) if vrec.exists() else None
    pinned = json.loads(env.record.read_text()) if env.record.exists() else None
    return proc, validator, pinned
