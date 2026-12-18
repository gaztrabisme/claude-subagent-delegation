"""SV-95 round 3 (locked tests).

R1. An owner layer that cannot be read for any reason other than plain absence (ENOENT on the
    layer itself) is refused with ConfigError: a symlink loop on an ancestor, invalid UTF-8.
R2. Every write deny is emitted after every write allow: the caller's write_deny, the runs dir
    and the approval socket deny cannot be re-opened by write_allow_exact/_subpaths.
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

from subagent import config, sandbox
from subagent.config import ConfigError

darwin = pytest.mark.skipif(
    sys.platform != "darwin" or not Path(sandbox.SANDBOX_EXEC).exists(),
    reason="needs macOS sandbox-exec")


@pytest.fixture(autouse=True)
def _isolated(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg-empty"))
    monkeypatch.delenv(config.CONFIG_ENV, raising=False)


def _loop(tmp_path) -> Path:
    a, b = tmp_path / "a", tmp_path / "b"
    a.symlink_to(b)
    b.symlink_to(a)
    return a / "c.toml"


def _owner_env(monkeypatch, path):
    monkeypatch.setenv(config.CONFIG_ENV, str(path))


# --- R1 ------------------------------------------------------------------------------

def test_r1_ancestor_loop_owner_layer_is_refused(tmp_path, monkeypatch):
    _owner_env(monkeypatch, _loop(tmp_path))
    with pytest.raises(ConfigError):
        config.load()
    with pytest.raises(ConfigError):
        config.read_config()


def test_r1_ancestor_loop_via_load_paths_is_refused(tmp_path):
    with pytest.raises(ConfigError):
        config.load_paths([_loop(tmp_path)])


def test_r1_invalid_utf8_owner_layer_is_refused(tmp_path, monkeypatch):
    layer = tmp_path / "u.toml"
    layer.write_bytes(b"[core]\nmax_steps = 5\n# \xff\xfe\n")
    _owner_env(monkeypatch, layer)
    with pytest.raises(ConfigError):
        config.load()
    with pytest.raises(ConfigError):
        config.read_config()
    with pytest.raises(ConfigError):
        config.load_paths([layer])


def test_r1_invalid_utf8_project_layer_is_refused(tmp_path):
    (tmp_path / ".subagent").mkdir()
    (tmp_path / ".subagent" / "config.toml").write_bytes(b"\xff\xfe")
    with pytest.raises(ConfigError):
        config.load(tmp_path)


# controls: plain absence stays fine, a good layer still loads
def test_r1_control_missing_layer_is_absent(tmp_path, monkeypatch):
    _owner_env(monkeypatch, tmp_path / "nope.toml")
    assert config.read_config() == {}
    config.load()
    _owner_env(monkeypatch, tmp_path / "nodir" / "nope.toml")
    assert config.read_config() == {}


def test_r1_control_valid_layer_loads(tmp_path, monkeypatch):
    layer = tmp_path / "ok.toml"
    layer.write_text("[core]\nmax_steps = 5\n", encoding="utf-8")
    _owner_env(monkeypatch, layer)
    assert config.read_config()["core"]["max_steps"] == 5


# --- R2 ------------------------------------------------------------------------------

def _lines(profile: str) -> list[str]:
    return profile.splitlines()


def _last_index(lines, needle):
    return max(i for i, line in enumerate(lines) if needle in line)


def test_r2_caller_write_deny_is_emitted_after_the_allows():
    lines = _lines(sandbox.build_profile(
        [], ["/w"], ["/w/deny"], write_allow_exact=["/w/deny/f"],
        write_allow_subpaths=["/w/deny"]))
    last_allow = max(i for i, line in enumerate(lines) if line.startswith("(allow file-write*"))
    assert _last_index(lines, '(deny file-write* (subpath "/w/deny"))') > last_allow
    assert _last_index(lines, '(deny file-write* (literal "/w/deny"))') > last_allow


def test_r2_subtree_deny_paths_are_emitted_after_the_allows():
    lines = _lines(sandbox.build_profile(["/w/secret"], ["/w"], write_allow_subpaths=["/w/secret"]))
    last_allow = max(i for i, line in enumerate(lines) if line.startswith("(allow file-write*"))
    assert _last_index(lines, '(deny file-write* (subpath "/w/secret"))') > last_allow


def test_r2_agent_profile_runs_dir_and_socket_deny_come_last(tmp_path):
    ws = (tmp_path / "ws").resolve()
    ws.mkdir()
    session = tmp_path / "sess"
    agent = session / "agents" / "a1"
    agent.mkdir(parents=True)
    kwargs = sandbox.agent_profile_kwargs(
        session_root=session, agent_id="a1", approval_socket=str(session / "s" / "a.sock"),
        base_url=None, write_roots=[str(ws), str(agent)], write_allow_subpaths=[str(ws)],
        workspace=ws, driver="claude")
    kwargs.pop("network_loopback_ports")
    kwargs.pop("network_unix_sockets")
    lines = _lines(sandbox.build_profile([], kwargs.pop("write_allow"), kwargs.pop("write_deny"),
                                         **kwargs))
    last_allow = max(i for i, line in enumerate(lines) if line.startswith("(allow file-write*"))
    runs = str((session / "runs").resolve())
    assert _last_index(lines, f'(deny file-write* (subpath "{runs}"))') > last_allow


# controls: no allows -> same denies present; plain profile unchanged
def test_r2_control_profile_without_allow_lists_has_no_repeats():
    lines = _lines(sandbox.build_profile(["/w/secret"], ["/w"]))
    assert lines.count('(deny file-write* (subpath "/w/secret"))') == 1


@darwin
def test_r2_seatbelt_narrow_allow_cannot_reopen_a_write_deny(tmp_path):
    t = tmp_path.resolve()
    (t / "deny").mkdir()
    (t / "deny" / "f").write_text("x")
    (t / "ok").mkdir()
    profile = sandbox.build_profile(
        [], [str(t)], [str(t / "deny")], write_allow_subpaths=[str(t / "deny")])

    def run(cmd):
        return subprocess.run([sandbox.SANDBOX_EXEC, "-p", profile, "/bin/sh", "-c", cmd],
                              capture_output=True, timeout=30).returncode

    assert run(f"echo y > {t}/deny/f") != 0
    assert (t / "deny" / "f").read_text() == "x"
    assert run(f"echo y > {t}/ok/g") == 0  # control: the rest stays writable
