"""Shared helpers and fixtures for the owner-reviewed secret allowlist (SV-103).

Secret-shaped test values are always built at runtime: this repository's staging
scanner would otherwise flag the test file itself.
"""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
from typing import Any

import pytest

from tests.conftest import git_add_all, git_init_repo


def fake_key(tag: str = "x") -> str:
    return "sk-" + (tag * 24)


def make_repo(path: Path) -> Path:
    path.mkdir(parents=True, exist_ok=True)
    git_init_repo(path)
    return path


def write_tracked(repo: Path, rel: str, data: bytes | str) -> Path:
    target = repo / rel
    target.parent.mkdir(parents=True, exist_ok=True)
    if isinstance(data, bytes):
        target.write_bytes(data)
    else:
        target.write_text(data, encoding="utf-8")
    git_add_all(repo)
    return target


def sha256_file(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def make_allow_file(path: Path, entries: list[dict[str, Any]], *, version: Any = 1) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    os.chmod(path.parent, 0o700)
    path.write_text(json.dumps({"version": version, "entries": entries}), encoding="utf-8")
    os.chmod(path, 0o600)
    return path


def entry(repo: Path, rel: str, digest: str, reason: str = "test fixture") -> dict[str, Any]:
    return {
        "repo": str(repo.resolve()),
        "path": rel,
        "sha256": digest,
        "reason": reason,
    }


@pytest.fixture
def repo_and_secret(tmp_path: Path) -> tuple[Path, Path, str, str]:
    repo = make_repo(tmp_path / "repo")
    rel = "tests/fixtures/leak.py"
    target = write_tracked(repo, rel, f"KEY = {fake_key()!r}\n")
    return repo, target, rel, sha256_file(target)
