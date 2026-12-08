"""Fixtures for the IMG-1 tests: a fake `container` CLI on PATH that knows `build`, and a
copy of the repository's images/ directory the build command can run against."""

from __future__ import annotations

import json
import shutil
import stat
import sys
import tomllib
from dataclasses import dataclass
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
IMAGES = REPO / "images"
FAKE = Path(__file__).resolve().parent / "fake_build_container.py"
CLAUDE_TAG = "subagent-claude:v1"
VERIFY_TAG = "subagent-verify-py:v1"
HOST_SECRETS = {
    "ANTHROPIC_API_KEY": "sk-ant-hostsecret-111",
    "GITHUB_TOKEN": "ghp_hostsecret444",
    "AWS_SECRET_ACCESS_KEY": "aws-hostsecret-555",
}


def load_pins() -> dict:
    return tomllib.loads((IMAGES / "pins.toml").read_text())


@dataclass
class Build:
    state: Path
    images_dir: Path
    lock: Path

    def calls(self) -> list[dict]:
        path = self.state / "calls.jsonl"
        if not path.exists():
            return []
        return [json.loads(line) for line in path.read_text().splitlines() if line.strip()]

    def builds(self) -> list[dict]:
        return [c for c in self.calls() if c.get("sub") == "build"]

    def add_image(self, tag: str, digest: str = "sha256:" + "c" * 64) -> None:
        path = self.state / "images.json"
        data = json.loads(path.read_text()) if path.exists() else {}
        data[tag] = digest
        path.write_text(json.dumps(data))

    def images(self) -> dict:
        path = self.state / "images.json"
        return json.loads(path.read_text()) if path.exists() else {}

    def scenario(self, **knobs) -> None:
        (self.state / "scenario.json").write_text(json.dumps(knobs))

    def argv(self, *extra: str) -> list[str]:
        return ["vm", "build-images", "--images-dir", str(self.images_dir),
                "--lock", str(self.lock), *extra]


@pytest.fixture
def build(tmp_path, monkeypatch) -> Build:
    root = tmp_path / "fakeroot"
    bin_dir = root / "bin"
    state = root / "state"
    bin_dir.mkdir(parents=True)
    state.mkdir()
    wrapper = bin_dir / "container"
    wrapper.write_text(
        f"#!/bin/sh\nFAKE_BUILD_STATE={state} exec {sys.executable} {FAKE} \"$@\"\n")
    wrapper.chmod(wrapper.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP)
    monkeypatch.setenv("PATH", f"{bin_dir}:/usr/bin:/bin")
    for name, value in HOST_SECRETS.items():
        monkeypatch.setenv(name, value)
    images_dir = tmp_path / "images"
    shutil.copytree(IMAGES, images_dir)
    env = Build(state, images_dir, tmp_path / "locks" / "vm_images.lock")
    env.lock.parent.mkdir()
    pins = load_pins()
    env.add_image(pins["base"]["claude"], pins["base"]["claude"].rpartition("@")[2])
    env.add_image(pins["base"]["verify_py"], pins["base"]["verify_py"].rpartition("@")[2])
    return env
