"""SV-95 (worker profile): the Seatbelt profile write-denies the config layers.

Defence in depth under the loader rule: a worker's profile must not let it write
`<workspace>/.subagent/config.toml`, nor an owner layer the owner keeps inside the
workspace, while the report files the worker is meant to write stay writable.
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

from subagent import config, sandbox


def _profile(tmp_path: Path, ws: Path) -> dict:
    session = tmp_path / "sess"
    session.mkdir(parents=True, exist_ok=True)
    agent = session / "agents" / "a1"
    agent.mkdir(parents=True, exist_ok=True)
    return sandbox.agent_profile_kwargs(
        session_root=session, agent_id="a1", approval_socket=str(session / "s" / "a.sock"),
        base_url=None, write_roots=[str(ws), str(agent)], workspace=ws, driver="claude")


@pytest.fixture
def ws(tmp_path) -> Path:
    path = tmp_path / "ws"
    path.mkdir()
    return path


def _denied(kwargs: dict) -> list[str]:
    return [str(p) for p in kwargs["write_deny"]]


def test_sv95_profile_denies_the_project_layer(tmp_path, ws):
    assert str(ws / ".subagent" / "config.toml") in _denied(_profile(tmp_path, ws))


def test_sv95_profile_does_not_deny_the_whole_state_dir(tmp_path, ws):
    # Reports (result.json, test_change_request.md, review/*.json) must stay writable.
    denied = _denied(_profile(tmp_path, ws))
    assert str(ws / ".subagent") not in denied


def test_sv95_profile_precreates_the_state_dir_as_a_real_directory(tmp_path, ws):
    assert not (ws / ".subagent").exists()
    _profile(tmp_path, ws)
    state = ws / ".subagent"
    assert state.is_dir() and not state.is_symlink()


def test_sv95_profile_keeps_an_existing_state_dir_and_its_files(tmp_path, ws):
    (ws / ".subagent").mkdir()
    (ws / ".subagent" / "PLAN.md").write_text("plan")
    _profile(tmp_path, ws)
    assert (ws / ".subagent" / "PLAN.md").read_text() == "plan"


def test_sv95_profile_refuses_a_symlinked_state_dir(tmp_path, ws):
    (ws / ".subagent").symlink_to(tmp_path)
    with pytest.raises(ValueError, match="real directory"):
        _profile(tmp_path / "x", ws)


def test_sv95_profile_refuses_a_state_dir_that_is_a_file(tmp_path, ws):
    (ws / ".subagent").write_text("not a dir")
    with pytest.raises(ValueError, match="real directory"):
        _profile(tmp_path / "y", ws)


def test_sv95_profile_still_denies_the_codex_dir(tmp_path, ws):
    assert str(ws / ".codex") in _denied(_profile(tmp_path, ws))


def test_sv95_subagent_config_file_inside_the_workspace_is_write_denied(
        tmp_path, ws, monkeypatch):
    named = ws / "owner.toml"
    named.write_text("[core]\nmax_steps = 5\n", encoding="utf-8")
    monkeypatch.setenv(config.CONFIG_ENV, str(named))
    assert str(named) in _denied(_profile(tmp_path / "a", ws))


def test_sv95_user_layer_inside_the_workspace_is_write_denied(tmp_path, ws, monkeypatch):
    (ws / "xdg" / "subagent").mkdir(parents=True)
    user = ws / "xdg" / "subagent" / "config.toml"
    user.write_text("", encoding="utf-8")
    monkeypatch.setenv("XDG_CONFIG_HOME", str(ws / "xdg"))
    assert str(user) in _denied(_profile(tmp_path / "b", ws))


def test_sv95_owner_layer_reached_through_a_symlinked_workspace_spelling_is_denied(
        tmp_path, ws, monkeypatch):
    (ws / "xdg" / "subagent").mkdir(parents=True)
    user = ws / "xdg" / "subagent" / "config.toml"
    user.write_text("", encoding="utf-8")
    alias = tmp_path / "alias"
    alias.symlink_to(ws)
    monkeypatch.setenv("XDG_CONFIG_HOME", str(alias / "xdg"))
    assert any(Path(p).resolve() == user.resolve() for p in _denied(_profile(tmp_path / "c", ws)))


def test_sv95_owner_layer_outside_the_workspace_is_not_added(tmp_path, ws, monkeypatch):
    named = tmp_path / "elsewhere" / "owner.toml"
    named.parent.mkdir()
    named.write_text("[core]\nmax_steps = 5\n", encoding="utf-8")
    monkeypatch.setenv(config.CONFIG_ENV, str(named))
    denied = _denied(_profile(tmp_path / "d", ws))
    assert not any("elsewhere" in p or "owner.toml" in p for p in denied)


@pytest.mark.skipif(sys.platform != "darwin" or not Path(sandbox.SANDBOX_EXEC).exists(),
                    reason="needs macOS sandbox-exec")
def test_sv95_seatbelt_blocks_project_layer_writes_but_not_report_files(tmp_path):
    ws = (tmp_path / "ws").resolve()
    ws.mkdir()
    kwargs = _profile(tmp_path, ws)
    layer = ws / ".subagent" / "config.toml"
    layer.write_text("[core]\nsummary_tokens = 9\n")
    kwargs.pop("network_loopback_ports")
    kwargs.pop("network_unix_sockets")
    profile = sandbox.build_profile([], kwargs.pop("write_allow"), kwargs.pop("write_deny"),
                                    **kwargs)

    def run(cmd: str) -> int:
        return subprocess.run([sandbox.SANDBOX_EXEC, "-p", profile, "/bin/sh", "-c", cmd],
                              cwd=ws, capture_output=True, timeout=30).returncode

    assert run("echo '[guard]' >> .subagent/config.toml") != 0
    assert run("echo '[guard]' > .subagent/config.toml") != 0
    assert run("ln .subagent/config.toml hl") != 0
    assert run("echo '[guard]' >> .SUBAGENT/CONFIG.TOML") != 0
    assert run("mv .subagent .moved") != 0
    assert run("mv .subagent/config.toml .subagent/old") != 0
    assert run("rm .subagent/config.toml") != 0
    assert run("echo '{}' > .subagent/result.json") == 0
    assert run("echo x > .subagent/test_change_request.md") == 0
    assert run("echo x > other.txt") == 0
    assert layer.read_text() == "[core]\nsummary_tokens = 9\n"
    assert not (ws / "hl").exists()


@pytest.mark.skipif(sys.platform != "darwin" or not Path(sandbox.SANDBOX_EXEC).exists(),
                    reason="needs macOS sandbox-exec")
def test_sv95_seatbelt_blocks_an_owner_layer_kept_inside_the_workspace(tmp_path, monkeypatch):
    ws = (tmp_path / "ws").resolve()
    ws.mkdir()
    owner = ws / "owner.toml"
    owner.write_text("[core]\nmax_steps = 5\n")
    monkeypatch.setenv(config.CONFIG_ENV, str(owner))
    kwargs = _profile(tmp_path, ws)
    kwargs.pop("network_loopback_ports")
    kwargs.pop("network_unix_sockets")
    profile = sandbox.build_profile([], kwargs.pop("write_allow"), kwargs.pop("write_deny"),
                                    **kwargs)
    rc = subprocess.run([sandbox.SANDBOX_EXEC, "-p", profile, "/bin/sh", "-c",
                         "echo '[guard]' >> owner.toml"], cwd=ws, capture_output=True,
                        timeout=30).returncode
    assert rc != 0
    assert owner.read_text() == "[core]\nmax_steps = 5\n"
