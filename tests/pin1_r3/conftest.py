"""PIN-1 round 3 fixtures: the pin1 environment, with a recording python stub in the pinned venv.

The real launcher must exec `<install>/venv/bin/python -I <install>/venv/bin/subagent-mcp args...`.
The python stub records what it was given; the entry stub records if it is ever run directly
(which the launcher must not do).
"""

# ruff: noqa: F811
from __future__ import annotations

import os
from pathlib import Path

from tests.pin1.conftest import (  # noqa: F401
    COMMIT,
    LAUNCHER,
    OTHER_COMMIT,
    Env,
    env,
    make_install,
    pin_for,
    snapshot,
)

PY_STUB = """#!/bin/sh
{
  printf 'PYARGC=%s\\n' "$#"
  for a in "$@"; do printf 'PYARG=%s\\n' "$a"; done
  printf 'PYTHONPATH=%s\\n' "${PYTHONPATH-<unset>}"
  printf 'PYTHONHOME=%s\\n' "${PYTHONHOME-<unset>}"
  printf 'PYTHONSTARTUP=%s\\n' "${PYTHONSTARTUP-<unset>}"
  printf 'PYTHONUSERBASE=%s\\n' "${PYTHONUSERBASE-<unset>}"
  printf 'COMMIT=%s\\n' "$SUBAGENT_SERVED_COMMIT"
  printf 'FROMFILE=%s\\n' "$PIN1_FROM_ENVFILE"
} > "$PIN1_RECORD"
exit 0
"""

ENTRY_STUB = """#!/bin/sh
echo ran > "$PIN1_ENTRY_RAN"
exit 0
"""


def install_stubs(root: Path, commit: str = COMMIT) -> Path:
    inst = make_install(root, commit)
    py = inst / "venv" / "bin" / "python"
    py.write_text(PY_STUB)
    py.chmod(0o755)
    ep = inst / "venv" / "bin" / "subagent-mcp"
    ep.write_text(ENTRY_STUB)
    ep.chmod(0o755)
    return inst


def record(env) -> dict[str, list[str]]:
    out: dict[str, list[str]] = {}
    for line in env.record.read_text().splitlines():
        key, _, value = line.partition("=")
        out.setdefault(key, []).append(value)
    return out


def run(env, *args, **kw):
    kw["env_override"] = dict(kw.get("env_override") or {})
    kw["env_override"].setdefault("PIN1_ENTRY_RAN", str(env.out / "entry_ran.txt"))
    return env.run(*args, **kw)


def entry_ran(env) -> bool:
    return (env.out / "entry_ran.txt").exists()


def replace_with_symlink(path: Path, target: Path) -> None:
    if path.is_dir() and not path.is_symlink():
        for child in sorted(path.rglob("*"), key=lambda p: len(p.parts), reverse=True):
            child.rmdir() if child.is_dir() and not child.is_symlink() else child.unlink()
        path.rmdir()
    elif path.exists() or path.is_symlink():
        path.unlink()
    os.symlink(target, path)
