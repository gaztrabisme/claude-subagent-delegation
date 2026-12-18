"""Fixtures for the P2 isolation tests: a fake `container` CLI on PATH, shims that
record any sudo/pfctl/launchctl call, and helpers to read what the backend ran.

Nothing here talks to a real VM, network or root. See wiki/status/p2/CONTRACT.md.
"""

from __future__ import annotations

import json
import os
import stat
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest

FAKE = Path(__file__).resolve().parents[1] / "fakes" / "fake_container"
TAG = "subagent-claude:v1"
GOOD = "sha256:" + "a" * 64
OTHER = "sha256:" + "b" * 64
TOKEN = "slot-token-3f9c1d7e5b2a4c60"
HOST_SECRETS = {
    "ANTHROPIC_API_KEY": "sk-ant-hostsecret-111",
    "GLM_API_KEY": "glm-hostsecret-222",
    "DEEPSEEK_API_KEY": "ds-hostsecret-333",
    "GITHUB_TOKEN": "ghp_hostsecret444",
    "AWS_SECRET_ACCESS_KEY": "aws-hostsecret-555",
}
FORBIDDEN_TOOLS = ("sudo", "pfctl", "launchctl", "su", "doas")


@dataclass
class FakeEnv:
    state: Path
    bin: Path
    forbidden_log: Path

    def calls(self) -> list[dict[str, Any]]:
        path = self.state / "calls.jsonl"
        if not path.exists():
            return []
        return [json.loads(line) for line in path.read_text().splitlines() if line.strip()]

    def subs(self, *names: str) -> list[dict[str, Any]]:
        return [c for c in self.calls() if c["sub"] in names]

    def runs(self) -> list[dict[str, Any]]:
        return self.subs("run")

    def named_runs(self, prefix: str) -> list[dict[str, Any]]:
        return [c for c in self.runs()
                if str(c["parsed"]["other"].get("name", "")).startswith(prefix)]

    def worker_runs(self) -> list[dict[str, Any]]:
        return self.named_runs("subagent-run-")

    def state_json(self) -> dict[str, Any]:
        path = self.state / "state.json"
        if not path.exists():
            return {"networks": {}, "volumes": {}, "containers": {}, "images": {}, "chown": []}
        return json.loads(path.read_text())

    def save_state(self, data: dict[str, Any]) -> None:
        (self.state / "state.json").write_text(json.dumps(data))

    def scenario(self, **knobs: Any) -> None:
        path = self.state / "scenario.json"
        data = json.loads(path.read_text()) if path.exists() else {}
        data.update(knobs)
        path.write_text(json.dumps(data))

    def clear_scenario(self, *keys: str) -> None:
        path = self.state / "scenario.json"
        data = json.loads(path.read_text()) if path.exists() else {}
        for key in keys:
            data.pop(key, None)
        path.write_text(json.dumps(data))

    def add_image(self, tag: str, digest: str) -> None:
        data = self.state_json()
        data["images"][tag] = {"digest": digest}
        self.save_state(data)

    def remove_image(self, tag: str) -> None:
        data = self.state_json()
        data["images"].pop(tag, None)
        self.save_state(data)

    def edit_network(self, name: str, **fields: Any) -> None:
        data = self.state_json()
        data["networks"][name].update(fields)
        self.save_state(data)

    def drop_network(self, name: str) -> None:
        data = self.state_json()
        data["networks"].pop(name, None)
        self.save_state(data)

    def edit_volume(self, name: str, **fields: Any) -> None:
        data = self.state_json()
        data["volumes"][name].update(fields)
        self.save_state(data)

    def volume_dir(self, name: str) -> Path:
        return self.state / "volumes" / name

    def forbidden_calls(self) -> list[str]:
        if not self.forbidden_log.exists():
            return []
        return self.forbidden_log.read_text().splitlines()

    def resources(self) -> dict[str, list[str]]:
        data = self.state_json()
        return {"networks": sorted(data["networks"]), "volumes": sorted(data["volumes"]),
                "containers": sorted(data["containers"])}


@pytest.fixture
def fake(tmp_path, monkeypatch) -> FakeEnv:
    root = tmp_path / "fakeroot"
    bin_dir = root / "bin"
    state = root / "state"
    bin_dir.mkdir(parents=True)
    state.mkdir()
    wrapper = bin_dir / "container"
    wrapper.write_text(
        f"#!/bin/sh\nFAKE_CONTAINER_STATE={state} exec {sys.executable} {FAKE} \"$@\"\n")
    log = root / "forbidden.log"
    for tool in FORBIDDEN_TOOLS:
        shim = bin_dir / tool
        shim.write_text(f"#!/bin/sh\necho \"{tool} $*\" >> {log}\nexit 1\n")
    for path in bin_dir.iterdir():
        path.chmod(path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP)
    # PATH holds only the shims and the system basics, so the real `container` is unreachable.
    monkeypatch.setenv("PATH", f"{bin_dir}:/usr/bin:/bin")
    for name, value in HOST_SECRETS.items():
        monkeypatch.setenv(name, value)
    env = FakeEnv(state, bin_dir, log)
    env.add_image(TAG, GOOD)
    return env


@pytest.fixture
def lock_file(tmp_path) -> Path:
    path = tmp_path / "vm_images.lock"
    path.write_text(json.dumps({TAG: GOOD}))
    return path


@pytest.fixture
def make_cfg(tmp_path, lock_file):
    from subagent.vm import VmConfig

    def build(**over: Any):
        params: dict[str, Any] = {
            "lock_path": lock_file, "state_dir": tmp_path / "vmstate", "slots": 4,
            "proxy_port": 8787, "canary": "off",
        }
        params.update(over)
        return VmConfig(**params)

    return build


@pytest.fixture
def cfg(make_cfg):
    return make_cfg()


@pytest.fixture
def backend(fake, cfg):
    from subagent.vm import AppleContainerBackend

    return AppleContainerBackend(cfg)


@pytest.fixture
def make_backend(fake, make_cfg):
    from subagent.vm import AppleContainerBackend

    def build(trace=None, **over: Any):
        return AppleContainerBackend(make_cfg(**over), trace=trace)

    return build


def _git(cwd: Path, *args: str) -> None:
    env = {
        "PATH": "/usr/bin:/bin:/usr/local/bin:/opt/homebrew/bin",
        "HOME": str(cwd),
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_CONFIG_GLOBAL": os.devnull,
        "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.invalid",
        "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.invalid",
    }
    done = subprocess.run(["git", *args], cwd=cwd, env=env, capture_output=True, text=True)
    assert done.returncode == 0, f"git {args}: {done.stderr}"


@pytest.fixture
def worktree(tmp_path) -> Path:
    """A real linked git worktree (`.git` is a file) whose files are tracked."""
    main = tmp_path / "main-repo"
    (main / "src").mkdir(parents=True)
    (main / "tests").mkdir()
    (main / "src" / "a.py").write_text("print('a')\n")
    (main / "src" / "b.py").write_text("print('b')\n")
    (main / "tests" / "test_a.py").write_text("def test_a():\n    assert True\n")
    (main / "README.md").write_text("readme\n")
    _git(main, "init", "-q", "-b", "main")
    _git(main, "add", "-A")
    _git(main, "commit", "-q", "-m", "init")
    wt = tmp_path / "pkg-worktree"
    _git(main, "worktree", "add", "-q", "-b", "pkg", str(wt))
    assert (wt / ".git").is_file()
    return wt


@pytest.fixture
def decoy(tmp_path) -> Path:
    """A folder next to the worktree that no copy-out may touch."""
    path = tmp_path / "decoy"
    path.mkdir()
    (path / "keep.txt").write_text("untouched\n")
    return path


@pytest.fixture
def spawned(monkeypatch):
    """Basename of every program the process starts through subprocess.Popen."""
    seen: list[str] = []
    real = subprocess.Popen

    class Spy(real):  # type: ignore[misc, valid-type]
        def __init__(self, args, *a, **kw):
            first = args if isinstance(args, (str, bytes, os.PathLike)) else (list(args) or [""])[0]
            seen.append(os.path.basename(os.fsdecode(first)))
            super().__init__(args, *a, **kw)

    monkeypatch.setattr(subprocess, "Popen", Spy)
    return seen


def flag(argv: list[str], *names: str) -> list[str]:
    """Every value given for any of `names`, handling `--x v` and `--x=v`."""
    out: list[str] = []
    for i, arg in enumerate(argv):
        for name in names:
            if arg == name and i + 1 < len(argv):
                out.append(argv[i + 1])
            elif arg.startswith(name + "=") and name.startswith("--"):
                out.append(arg.split("=", 1)[1])
    return out


def new_slot(backend, worktree, slot: int = 1, token: str = TOKEN):
    return backend.create(slot, worktree, slot_token=token)
