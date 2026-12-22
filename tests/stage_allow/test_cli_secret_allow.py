"""The owner CLI `subagent secret-allow scan|add` (SV-103)."""

from __future__ import annotations

import json
import os
from pathlib import Path

from subagent import cli
from tests.conftest import git_add_all
from tests.stage_allow.conftest import (
    entry,
    fake_key,
    make_allow_file,
    make_repo,
    sha256_file,
    write_tracked,
)


def _config(tmp_path: Path, allow_file: Path) -> Path:
    path = tmp_path / "config.toml"
    path.write_text(
        f'[vm]\nsecret_allow_file = "{allow_file}"\n', encoding="utf-8"
    )
    os.chmod(path, 0o600)
    return path


def test_scan_lists_matches_with_path_pattern_and_allowed_without_the_value(
    tmp_path, monkeypatch, capsys
):
    repo = make_repo(tmp_path / "repo")
    allowed_rel = "fixtures/allowed.txt"
    other_rel = "fixtures/other.txt"
    allowed_file = write_tracked(repo, allowed_rel, f"KEY={fake_key()}\n")
    write_tracked(repo, other_rel, f"KEY={fake_key('y')}\n")
    allow = make_allow_file(
        tmp_path / "allow" / "secrets.json",
        [entry(repo, allowed_rel, sha256_file(allowed_file))],
    )
    cfg = _config(tmp_path, allow)
    monkeypatch.setenv("SUBAGENT_CONFIG", str(cfg))

    assert cli.main(["secret-allow", "scan", str(repo)]) == 0
    out = capsys.readouterr().out
    assert allowed_rel in out and other_rel in out
    assert fake_key() not in out
    assert fake_key("y") not in out
    assert "pattern=" in out
    allowed_lines = [line for line in out.splitlines() if allowed_rel in line]
    other_lines = [line for line in out.splitlines() if other_rel in line]
    assert allowed_lines and all("allowed=yes" in line for line in allowed_lines)
    assert other_lines and all("allowed=no" in line for line in other_lines)


def test_add_writes_mode_600_atomically_and_refuses_untracked(
    tmp_path, monkeypatch, capsys
):
    repo = make_repo(tmp_path / "repo")
    rel = "fixtures/added.txt"
    target = write_tracked(repo, rel, f"KEY={fake_key()}\n")
    untracked = repo / "untracked.txt"
    untracked.write_text(f"KEY={fake_key('u')}\n", encoding="utf-8")
    allow = tmp_path / "allow" / "secrets.json"
    cfg = _config(tmp_path, allow)
    monkeypatch.setenv("SUBAGENT_CONFIG", str(cfg))

    assert cli.main([
        "secret-allow", "add", str(repo), rel, "--reason", "fixture key",
    ]) == 0
    assert allow.is_file()
    assert (allow.stat().st_mode & 0o777) == 0o600
    data = json.loads(allow.read_text(encoding="utf-8"))
    assert data == {
        "version": 1,
        "entries": [{
            "repo": str(repo.resolve()),
            "path": rel,
            "sha256": sha256_file(target),
            "reason": "fixture key",
        }],
    }
    before = allow.read_bytes()

    assert cli.main([
        "secret-allow", "add", str(repo), "untracked.txt", "--reason", "no",
    ]) != 0
    assert allow.read_bytes() == before
    assert sorted(p.name for p in allow.parent.iterdir()) == ["secrets.json"]

    symlink = repo / "link.txt"
    os.symlink(target, symlink)
    git_add_all(repo)
    assert cli.main([
        "secret-allow", "add", str(repo), "link.txt", "--reason", "no",
    ]) != 0
    assert allow.read_bytes() == before

    second = "fixtures/second.txt"
    second_target = write_tracked(repo, second, f"KEY={fake_key('s')}\n")
    assert cli.main([
        "secret-allow", "add", str(repo), second, "--reason", "second",
    ]) == 0
    assert (allow.stat().st_mode & 0o777) == 0o600
    after = json.loads(allow.read_text(encoding="utf-8"))
    assert len(after["entries"]) == 2
    assert after["entries"][1]["path"] == second
    assert after["entries"][1]["sha256"] == sha256_file(second_target)
    leftovers = [p.name for p in allow.parent.iterdir() if p.name != "secrets.json"]
    assert leftovers == []
