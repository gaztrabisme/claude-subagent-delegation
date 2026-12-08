"""Fixtures for the IMG-1 r2 tests: the IMG-1 fake `container` CLI on PATH, and a copy of
images/ whose pins.toml carries synthetic digest-pinned bases, so build behaviour is tested
independently of the repository's real pin values."""

from __future__ import annotations

import json
import re
import shutil
import stat
import sys
from dataclasses import dataclass
from pathlib import Path

import pytest

from ..img1.conftest import FAKE, HOST_SECRETS, IMAGES, REPO  # noqa: F401  (reused, not edited)

CLAUDE_DIGEST = "sha256:" + "a" * 64
VERIFY_DIGEST = "sha256:" + "b" * 64
CLAUDE_BASE = "node:22-slim@" + CLAUDE_DIGEST
VERIFY_BASE = "pybase:1@" + VERIFY_DIGEST
GOOD_VERSIONS = {"claude": "2.1.332", "uv": "0.6.11", "python": "3.12.8", "pytest": "8.3.4"}


def toml_value(value) -> str:
    if isinstance(value, str):
        return json.dumps(value)  # a JSON string is a valid TOML basic string
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float)):
        return repr(value)
    if isinstance(value, list):
        return "[" + ", ".join(toml_value(v) for v in value) + "]"
    raise TypeError(value)


def pins_text(claude_base=CLAUDE_BASE, verify_base=VERIFY_BASE, **versions) -> str:
    v = {**GOOD_VERSIONS, **versions}
    return (
        "[base]\n"
        f"claude = {toml_value(claude_base)}\n"
        f"verify_py = {toml_value(verify_base)}\n\n"
        f"[claude]\nversion = {toml_value(v['claude'])}\n\n"
        f"[uv]\nversion = {toml_value(v['uv'])}\n\n"
        f"[python]\nversion = {toml_value(v['python'])}\n\n"
        f"[pytest]\nversion = {toml_value(v['pytest'])}\n"
    )


def name_of(ref: str) -> str:
    """The name:tag part of a name:tag@digest ref."""
    return ref.split("@", 1)[0]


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

    def set_images(self, data: dict) -> None:
        (self.state / "images.json").write_text(json.dumps(data))

    def images(self) -> dict:
        path = self.state / "images.json"
        return json.loads(path.read_text()) if path.exists() else {}

    def add_base(self, ref: str, digest: str) -> None:
        """Register a local base under its full ref and under its name:tag, same digest, so
        either inspection style sees it."""
        data = self.images()
        data[ref] = digest
        data[name_of(ref)] = digest
        self.set_images(data)

    def write_pins(self, **kw) -> None:
        (self.images_dir / "pins.toml").write_text(pins_text(**kw))

    def write(self, name: str, text: str) -> None:
        (self.images_dir / name).write_text(text)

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
    env.write_pins()
    env.add_base(CLAUDE_BASE, CLAUDE_DIGEST)
    env.add_base(VERIFY_BASE, VERIFY_DIGEST)
    return env


DIGEST_REF = re.compile(r"[^\s@-][^\s@]*@sha256:[0-9a-f]{64}")
