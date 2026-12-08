"""CI-1 fixtures: the P2 fixtures with the CI-1 fake `container` on PATH.

The CI-1 fake (fakes/ci1_container.py) is the shared fake plus a volume whose root holds a
root-owned `lost+found`, and helper `exec` commands that really run (sandboxed) on the
volume directory. See SPEC.md.
"""

from __future__ import annotations

import json
import os
import stat
import subprocess
import sys
from pathlib import Path

import pytest

from ..p2_isolation.conftest import (  # noqa: F401
    FORBIDDEN_TOOLS,
    GOOD,
    HOST_SECRETS,
    TAG,
    TOKEN,
    FakeEnv,
    backend,
    cfg,
    lock_file,
    make_backend,
    make_cfg,
    new_slot,
    worktree,
)

CI1_FAKE = Path(__file__).resolve().parent / "fakes" / "ci1_container.py"
SANDBOX = "/usr/bin/sandbox-exec"

if sys.platform != "darwin":
    pytest.skip("the CI-1 fake confines helper commands with macOS Seatbelt",
                allow_module_level=True)


class Ci1Env(FakeEnv):
    def ci1(self) -> dict:
        path = self.state / "ci1.json"
        return json.loads(path.read_text()) if path.exists() else {"locks": {}}

    def lock(self, volume: str, rel: str, mode: str) -> None:
        """Make <volume>/<rel> behave as "rootowned" or "immutable" (see the fake)."""
        assert mode in ("rootowned", "immutable")
        data = self.ci1()
        data["locks"].setdefault(volume, {})[rel] = mode
        (self.state / "ci1.json").write_text(json.dumps(data))

    def unlock(self, volume: str, rel: str) -> None:
        data = self.ci1()
        data["locks"].get(volume, {}).pop(rel, None)
        (self.state / "ci1.json").write_text(json.dumps(data))

    def cli(self, *args: str, data: bytes = b"") -> subprocess.CompletedProcess:
        return subprocess.run(["container", *args], input=data, capture_output=True)


@pytest.fixture
def fake(tmp_path, monkeypatch) -> Ci1Env:
    probe = subprocess.run([SANDBOX, "-p", "(version 1)(allow default)", "/usr/bin/true"],
                           capture_output=True)
    if probe.returncode != 0:
        pytest.fail("sandbox-exec cannot run here; the CI-1 fake refuses to run helper "
                    f"commands unconfined: {probe.stderr.decode(errors='replace')}")
    root = tmp_path / "fakeroot"
    bin_dir = root / "bin"
    state = root / "state"
    bin_dir.mkdir(parents=True)
    state.mkdir()
    wrapper = bin_dir / "container"
    wrapper.write_text(
        f"#!/bin/sh\nFAKE_CONTAINER_STATE={state} exec {sys.executable} {CI1_FAKE} \"$@\"\n")
    log = root / "forbidden.log"
    for tool in FORBIDDEN_TOOLS:
        shim = bin_dir / tool
        shim.write_text(f"#!/bin/sh\necho \"{tool} $*\" >> {log}\nexit 1\n")
    for path in bin_dir.iterdir():
        path.chmod(path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP)
    monkeypatch.setenv("PATH", f"{bin_dir}:/usr/bin:/bin")
    for name, value in HOST_SECRETS.items():
        monkeypatch.setenv(name, value)
    env = Ci1Env(state, bin_dir, log)
    env.add_image(TAG, GOOD)
    assert os.access(wrapper, os.X_OK)
    return env
