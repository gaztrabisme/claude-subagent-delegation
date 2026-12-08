"""Fixtures for the IMG-2 tests: the IMG-1 fake `container` CLI on PATH (reused, not edited)
and a copy of images/ for `subagent vm build-images` to run against.

`build` writes a synthetic pins.toml that carries a [pytest] section, so the pytest pin is
tested independently of the repository's real values. `repo_build` keeps the repository's
own images/pins.toml and registers its real bases at their pinned digests."""

from __future__ import annotations

import json
import shutil
import stat
import sys
import tomllib
from dataclasses import dataclass
from pathlib import Path

import pytest

from ..img1.conftest import FAKE, HOST_SECRETS, IMAGES  # reused, not edited

CLAUDE_TAG = "subagent-claude:v1"
VERIFY_TAG = "subagent-verify-py:v1"
CLAUDE_DIGEST = "sha256:" + "a" * 64
VERIFY_DIGEST = "sha256:" + "b" * 64
CLAUDE_BASE = "node:22-slim@" + CLAUDE_DIGEST
VERIFY_BASE = "pybase:1@" + VERIFY_DIGEST
GOOD = {"claude": "2.1.332", "uv": "0.6.11", "python": "3.12.8", "pytest": "8.3.4"}
OMIT = object()
"""Pass as a version to leave that whole section out of pins.toml."""
NO_KEY = object()
"""Pass as a version to write the section header with no `version` key."""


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
    v = {**GOOD, **versions}
    out = ["[base]", f"claude = {toml_value(claude_base)}",
           f"verify_py = {toml_value(verify_base)}", ""]
    for section in ("claude", "uv", "python", "pytest"):
        value = v[section]
        if value is OMIT:
            continue
        out.append(f"[{section}]")
        if value is not NO_KEY:
            out.append(f"version = {toml_value(value)}")
        out.append("")
    return "\n".join(out)


def build_args(call) -> dict[str, str]:
    out = {}
    argv = call["argv"]
    for i, arg in enumerate(argv):
        if arg == "--build-arg" and i + 1 < len(argv):
            key, _, value = argv[i + 1].partition("=")
            out[key] = value
        elif arg.startswith("--build-arg="):
            key, _, value = arg.split("=", 1)[1].partition("=")
            out[key] = value
    return out


def tag_of(call) -> str:
    argv = call["argv"]
    for i, arg in enumerate(argv):
        if arg in ("-t", "--tag"):
            return argv[i + 1]
    raise AssertionError(f"no tag in {argv}")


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

    def build_for(self, tag: str) -> dict:
        found = [c for c in self.builds() if tag_of(c) == tag]
        assert len(found) == 1, f"expected one build of {tag}, got {len(found)}"
        return found[0]

    def images(self) -> dict:
        path = self.state / "images.json"
        return json.loads(path.read_text()) if path.exists() else {}

    def add_base(self, ref: str, digest: str) -> None:
        data = self.images()
        data[ref] = digest
        data[ref.split("@", 1)[0]] = digest
        (self.state / "images.json").write_text(json.dumps(data))

    def write_pins(self, **kw) -> None:
        (self.images_dir / "pins.toml").write_text(pins_text(**kw))

    def argv(self, *extra: str) -> list[str]:
        return ["vm", "build-images", "--images-dir", str(self.images_dir),
                "--lock", str(self.lock), *extra]


def _make(tmp_path, monkeypatch) -> Build:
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
    return env


@pytest.fixture
def build(tmp_path, monkeypatch) -> Build:
    env = _make(tmp_path, monkeypatch)
    env.write_pins()
    env.add_base(CLAUDE_BASE, CLAUDE_DIGEST)
    env.add_base(VERIFY_BASE, VERIFY_DIGEST)
    return env


@pytest.fixture
def repo_build(tmp_path, monkeypatch) -> Build:
    env = _make(tmp_path, monkeypatch)
    pins = tomllib.loads((IMAGES / "pins.toml").read_text())
    for key in ("claude", "verify_py"):
        ref = pins["base"][key]
        env.add_base(ref, ref.rpartition("@")[2])
    return env
