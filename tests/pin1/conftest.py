"""Fixtures for the PIN-1 launcher tests (see SPEC.md)."""

from __future__ import annotations

import json
import os
import subprocess
from dataclasses import dataclass, field
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
LAUNCHER = REPO / "scripts" / "mcp_launcher.sh"
COMMIT = "a" * 39 + "1"
OTHER_COMMIT = "b" * 39 + "2"

STUB = """#!/bin/sh
{
  printf 'ARGC=%s\\n' "$#"
  for a in "$@"; do printf 'ARG=%s\\n' "$a"; done
  printf 'COMMIT=%s\\n' "$SUBAGENT_SERVED_COMMIT"
  printf 'ENVVAR=%s\\n' "$PIN1_FROM_ENVFILE"
} > "$PIN1_RECORD"
exit 0
"""

HOME_STUB = """#!/bin/sh
echo ran > "$PIN1_HOME_RECORD"
exit 0
"""


def make_install(root: Path, commit: str, *, entry: bool = True) -> Path:
    inst = root / "installs" / commit
    bindir = inst / "venv" / "bin"
    bindir.mkdir(parents=True, exist_ok=True)
    py = bindir / "python"
    py.write_text('#!/bin/sh\n[ "$1" = "-I" ] || exit 97\nshift\nexec "$@"\n')
    py.chmod(0o755)
    if entry:
        ep = bindir / "subagent-mcp"
        ep.write_text(STUB)
        ep.chmod(0o755)
    return inst


def pin_for(root: Path, commit: str, **over) -> dict:
    inst = root / "installs" / commit
    data = {
        "commit": commit,
        "install_path": str(inst),
        "python": str(inst / "venv" / "bin" / "python"),
    }
    data.update(over)
    return data


def snapshot(*dirs: Path) -> dict[str, tuple]:
    snap: dict[str, tuple] = {}
    for d in dirs:
        for p in sorted(d.rglob("*")):
            if p.is_symlink():
                snap[str(p)] = ("link", os.readlink(p))
            elif p.is_file():
                st = p.stat()
                snap[str(p)] = ("file", st.st_size, st.st_mtime_ns, p.read_bytes())
            else:
                snap[str(p)] = ("dir",)
    return snap


@dataclass
class Env:
    tmp: Path
    home: Path
    root: Path
    out: Path
    envfile: Path
    commit: str = COMMIT
    extra_env: dict = field(default_factory=dict)

    @property
    def record(self) -> Path:
        return self.out / "record.txt"

    @property
    def home_record(self) -> Path:
        return self.out / "home_record.txt"

    @property
    def served(self) -> Path:
        return self.root / "served.json"

    def write_pin(self, **over) -> None:
        self.served.write_text(json.dumps(pin_for(self.root, self.commit, **over)))

    def run(self, *args: str, use_root_env: bool = True, env_override: dict | None = None):
        env = {
            "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
            "HOME": str(self.home),
            "PIN1_RECORD": str(self.record),
            "PIN1_HOME_RECORD": str(self.home_record),
        }
        if use_root_env:
            env["SUBAGENT_SESSION_ROOT"] = str(self.root)
        env.update(self.extra_env)
        if env_override:
            env.update(env_override)
        return subprocess.run(
            ["sh", str(LAUNCHER), *args],
            env=env,
            capture_output=True,
            text=True,
            cwd=str(self.tmp),
            timeout=30,
        )


@pytest.fixture
def env(tmp_path: Path) -> Env:
    tmp = tmp_path.resolve()
    home = tmp / "home"
    root = tmp / "root"
    out = tmp / "out"
    for d in (home, root, out, home / ".local" / "bin", home / ".config" / "agent-capabilities"):
        d.mkdir(parents=True, exist_ok=True)
    hs = home / ".local" / "bin" / "subagent-mcp"
    hs.write_text(HOME_STUB)
    hs.chmod(0o755)
    envfile = home / ".config" / "agent-capabilities" / "subagent.env"
    envfile.write_text("PIN1_FROM_ENVFILE=fromfile\n")
    e = Env(tmp=tmp, home=home, root=root, out=out, envfile=envfile)
    make_install(root, COMMIT)
    e.write_pin()
    return e
