"""CI-1 r2 fixtures: the CI-1 fixtures with the r2 wrapper (fakes/r2_container.py) on PATH,
and a spy on the host staging tree at the moment staging.copy_out reads it."""

from __future__ import annotations

import stat
import subprocess
import sys
from pathlib import Path

import pytest

from ..ci1.conftest import (  # noqa: F401
    FORBIDDEN_TOOLS,
    GOOD,
    HOST_SECRETS,
    SANDBOX,
    TAG,
    TOKEN,
    Ci1Env,
    backend,
    cfg,
    lock_file,
    make_backend,
    make_cfg,
    new_slot,
    worktree,
)

R2_FAKE = Path(__file__).resolve().parent / "fakes" / "r2_container.py"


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
        f"#!/bin/sh\nFAKE_CONTAINER_STATE={state} exec {sys.executable} {R2_FAKE} \"$@\"\n")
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
    return env


@pytest.fixture
def staged(monkeypatch) -> list[list[str]]:
    """Every path in the host staging tree, recorded when _extract_host_tar returns and
    again when staging.copy_out is called on it (one list per observation)."""
    from subagent import staging
    from subagent import vm as vm_module

    seen: list[list[str]] = []

    def listing(root: Path) -> list[str]:
        return sorted(p.relative_to(root).as_posix() for p in Path(root).rglob("*"))

    real_extract = vm_module._extract_host_tar

    def spy_extract(archive_path, root, **kw):
        result = real_extract(archive_path, root, **kw)
        seen.append(listing(root))
        return result

    real_copy_out = staging.copy_out

    def spy_copy_out(stage, *args, **kw):
        seen.append(listing(stage))
        return real_copy_out(stage, *args, **kw)

    monkeypatch.setattr(vm_module, "_extract_host_tar", spy_extract)
    monkeypatch.setattr(staging, "copy_out", spy_copy_out)
    return seen
