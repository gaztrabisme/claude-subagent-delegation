"""Codex forwards only environment names explicitly requested by the owner."""

import tomllib

import pytest

from subagent import cli


@pytest.mark.parametrize("original", [
    "",
    "[mcp_servers.subagent]\ncommand = 'old'\n",
    "[mcp_servers]\nsubagent = {command='old'}\n",
    "mcp_servers = {subagent={command='old'}}\n",
])
def test_codex_install_forwards_names_only(tmp_path, monkeypatch, capsys, original):
    path = tmp_path / ".codex/config.toml"
    path.parent.mkdir()
    path.write_text("title = 'keep'\n" + original)
    monkeypatch.setenv("DEEPSEEK_API_KEY", "must-not-be-copied")
    options = ["--force"] if original else []
    assert cli.main([
        "install", "--for", "codex", "--target-dir", str(tmp_path), *options,
        "--env-var", "DEEPSEEK_API_KEY", "--env-var", "SUBAGENT_CONFIG",
        "--env-var", "DEEPSEEK_API_KEY",
    ]) == 0
    cfg = tomllib.loads(path.read_text())
    assert cfg["title"] == "keep"
    assert cfg["mcp_servers"]["subagent"]["env_vars"] == ["DEEPSEEK_API_KEY", "SUBAGENT_CONFIG"]
    recorded = capsys.readouterr()
    assert "must-not-be-copied" not in path.read_text() + recorded.out + recorded.err


@pytest.mark.parametrize("harness,name", [
    ("gemini", "DEEPSEEK_API_KEY"), ("codex", "NAME=value"), ("codex", 'A"]\n[other]'),
    ("codex", "A,B"), ("codex", ""), ("codex", "1KEY"),
])
def test_reject_bad_forwarding_before_writing_files(tmp_path, capsys, harness, name):
    target = tmp_path / "target"
    result = cli.main([
        "install", "--for", harness, "--target-dir", str(target), "--env-var", name,
    ])
    assert result != 0
    assert not target.exists()
    assert "NAME=value" not in capsys.readouterr().err
