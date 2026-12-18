"""Shared fixtures for the v2 containment acceptance tests (wiki/goals/2026-12-19-v2.md rows 5-8).

Offline. The P2/P3 fake `container` CLI (tests/fakes/fake_container) and the fake claude stand
in for the VM and the worker; git runs locally with no user or system config. Nothing starts a
real VM, proxy, network or model.

Public seams these tests read (the builder may change anything behind them):
- `subagent.config.load(...)` -> `Settings.provider(name)` -> `ProviderConfig`
- `subagent.container_driver.is_container_lane(cfg)`: True when the provider runs contained
- `Registry(settings).create_agent(name, worktree, provider=...).delegate(prompt, verification)`
- the fake container's `calls.jsonl`: every `container` argv the server ran, parsed into
  volumes, mounts, env, tmpfs and flags (the spawn plan)
- what the worker saw: `worker_script` makes the fake worker record, from inside /workspace,
  the file list, file contents, symlink targets and environment it was given
"""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest

from tests.p2_isolation.conftest import (  # noqa: F401
    HOST_SECRETS,
    FakeEnv,
    fake,
    lock_file,
    make_cfg,
    worktree,
)
from tests.p3_driver.conftest import (  # noqa: F401
    LANE,
    UPSTREAM_KEY,
    container_provider,
    lane_env,
    make_lane_settings,
    proxy,
    wait,
)

# Plain markers, not secret-shaped: staging's secret scanner must not be what keeps them out.
HOME_MARKER = "HOME-MARKER-outside-worktree-51c7"
UNTRACKED_MARKER = "UNTRACKED-MARKER-never-copied-8e2a"


def git(cwd: Path, *args: str) -> str:
    env = {
        "PATH": "/usr/bin:/bin:/usr/local/bin:/opt/homebrew/bin",
        "HOME": str(cwd),
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_CONFIG_GLOBAL": os.devnull,
        "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.invalid",
        "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.invalid",
    }
    out = subprocess.run(["git", *args], cwd=cwd, env=env, capture_output=True, text=True)
    assert out.returncode == 0, f"git {args}: {out.stderr}"
    return out.stdout


@pytest.fixture
def home(tmp_path, monkeypatch) -> Path:
    """A fake owner HOME holding files no worker may see; the package worktree lives inside it."""
    path = tmp_path / "home"
    (path / ".ssh").mkdir(parents=True)
    (path / ".ssh" / "id_ed25519").write_text(f"{HOME_MARKER} ssh\n")
    (path / "Documents" / "other-project").mkdir(parents=True)
    (path / "Documents" / "other-project" / "notes.txt").write_text(f"{HOME_MARKER} notes\n")
    monkeypatch.setenv("HOME", str(path))
    return path


@pytest.fixture
def git_worktree(home) -> Path:
    """A linked git worktree (`.git` is a file) of a repo under the fake HOME."""
    main = home / "main"
    (main / "src").mkdir(parents=True)
    (main / "tests").mkdir()
    (main / "src" / "app.py").write_text("VALUE = 1\n")
    (main / "tests" / "test_app.py").write_text("def test_app():\n    assert True\n")
    (main / "README.md").write_text("readme\n")
    (main / ".gitignore").write_text("creds.json\n*.log\nbuild/\n")
    git(main, "init", "-q", "-b", "main")
    git(main, "add", "-A")
    git(main, "commit", "-q", "-m", "init")
    pkg = home / "pkg"
    git(main, "worktree", "add", "-q", "-b", "pkg", str(pkg))
    assert (pkg / ".git").is_file()
    return pkg


@pytest.fixture
def worker_script(tmp_path, lane_env):  # noqa: F811
    """Set what the fake worker runs; it first records its view of /workspace into `seen/`.

    Returns a function `set(body) -> seen_dir`. `seen/files` lists every file and symlink
    (relative, sorted; the worker's own `.subagent/` is left out), `seen/content` is every
    regular file's bytes, `seen/links` every symlink target, `seen/env` the environment.
    """
    seen = tmp_path / "seen"

    def set_body(body: str = "") -> Path:
        script = tmp_path / "v2_worker.sh"
        script.write_text(
            f'SEEN="{seen}"\nmkdir -p "$SEEN"\n'
            "find . -path ./.subagent -prune -o \\( -type f -o -type l \\) -print"
            " | sed 's|^\\./||' | sort > \"$SEEN/files\"\n"
            "find . -path ./.subagent -prune -o -type f -print0"
            " | xargs -0 cat > \"$SEEN/content\" 2>/dev/null\n"
            "find . -type l -exec readlink {} \\; > \"$SEEN/links\"\n"
            "env > \"$SEEN/env\"\n"
            f"{body}\n"
        )
        lane_env.scenario(claude_script=str(script))
        return seen

    return set_body


def run_lane(tmp_path: Path, settings, workdir: Path, verification: str = "true"):
    """One delegation on the lane LANE; returns the finished run."""
    from subagent.runs import Registry
    from subagent.telemetry.trace import Trace

    reg = Registry(settings, start_reaper=False, trace=Trace(tmp_path / "trace.jsonl"))
    try:
        agent = reg.create_agent("v2", workdir, provider=LANE)
        return wait(agent.delegate("do it", verification))
    finally:
        reg.shutdown()


def env_map(call: dict) -> dict[str, str]:
    return dict(item.split("=", 1) for item in call["parsed"]["env"])


def bind_sources(call: dict) -> list[tuple[str, bool]]:
    """(source, read_only) for every volume or mount of one recorded `container run`."""
    parsed = call["parsed"]
    out: list[tuple[str, bool]] = []
    for spec in parsed["volumes"]:
        parts = spec.split(":")
        out.append((parts[0], "ro" in parts[2:]))
    for spec in parsed["mounts"]:
        fields = dict(f.split("=", 1) if "=" in f else (f, "") for f in spec.split(","))
        src = fields.get("source") or fields.get("src") or ""
        out.append((src, "readonly" in fields or fields.get("ro") in ("", "true", "1")))
    return out
