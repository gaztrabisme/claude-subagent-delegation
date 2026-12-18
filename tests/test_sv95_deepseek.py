"""SV-95 DeepSeek spec-check probe (locked tests).

D1. A project config nested far past any real document must be refused with a ConfigError,
    never a RecursionError out of the parser or the key walkers.
D2. A non-finite number (nan, inf, 1e999) or one too large for a float in a numeric key must
    be refused with a ConfigError, never a ValueError/OverflowError out of the getters or
    out of a later use of the setting.
D3. A write allow list (`write_allow_exact`, `write_allow_subpaths`) is emitted after the
    deny rules, and a later SBPL rule wins; the config-layer denies must therefore come
    last (`write_deny_last`), so no allow list can re-open a project or owner layer.
D4. A symlink loop at a layer path or on the way to it must be refused with ValueError
    (spawn side) or ConfigError (loader side), never a RuntimeError, and a looped layer
    must not read as "absent".
"""

from __future__ import annotations

import os
import subprocess
import sys

import pytest

from subagent import config, sandbox
from subagent.config import ConfigError

darwin = pytest.mark.skipif(sys.platform != "darwin", reason="Seatbelt is macOS only")


def _project(tmp_path, text: str):
    (tmp_path / ".subagent").mkdir(exist_ok=True)
    (tmp_path / ".subagent" / "config.toml").write_text(text)
    return tmp_path


@pytest.fixture(autouse=True)
def _isolated(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg-empty"))
    monkeypatch.delenv(config.CONFIG_ENV, raising=False)


# --- D1 ------------------------------------------------------------------------------

N = 50_000


@pytest.mark.parametrize("text", [
    "[core]\ntranscript_limit = " + "[" * N + "]" * N + "\n",
    "x = " + "[" * N + "]" * N + "\n",
    "x = " + "{a=" * 5000 + "1" + "}" * 5000 + "\n",
    "[" + ".".join(f"a{i}" for i in range(20_000)) + "]\n",
    "[core." + ".".join(f"a{i}" for i in range(20_000)) + "]\n",
], ids=["array-in-safe-key", "array", "inline-table", "dotted-header", "dotted-header-core"])
def test_d1_deep_project_layer_is_a_config_error(tmp_path, text):
    root = _project(tmp_path, text)
    with pytest.raises(ConfigError):
        config.load(root)
    with pytest.raises(ConfigError):
        config.read_config(root)


def test_d1_deep_blob_is_a_config_error(tmp_path):
    path = tmp_path / ".subagent" / "config.toml"
    blob = ("x = " + "[" * N + "]" * N + "\n").encode()
    with pytest.raises(ConfigError):
        config.load_blobs([(path, blob)])


def test_d1_deep_owner_layer_is_a_config_error(tmp_path, monkeypatch):
    owner = tmp_path / "owner.toml"
    owner.write_text("[" + ".".join(f"a{i}" for i in range(20_000)) + "]\n")
    monkeypatch.setenv(config.CONFIG_ENV, str(owner))
    with pytest.raises(ConfigError):
        config.load(None)


def test_d1_reasonable_nesting_still_loads(tmp_path):
    root = _project(tmp_path, "[core]\ntranscript_limit = 10\n[loop]\nno_narration = true\n")
    assert config.load(root).transcript_limit == 10


def test_d1_directory_at_the_layer_path_is_a_config_error_and_leaks_no_fd(tmp_path):
    """Opus F1: fdopen raised IsADirectoryError and left the descriptor open."""
    (tmp_path / ".subagent" / "config.toml").mkdir(parents=True)
    before = len(os.listdir("/dev/fd"))
    for _ in range(20):
        with pytest.raises(ConfigError):
            config.load(tmp_path)
    assert len(os.listdir("/dev/fd")) <= before + 1


# --- D2 ------------------------------------------------------------------------------


@pytest.mark.parametrize("table,key", [
    ("core", "transcript_limit"), ("core", "summary_tokens"), ("core", "chars_per_token"),
])
@pytest.mark.parametrize("value", ["nan", "inf", "-inf", "1e999", "9" * 400],
                         ids=["nan", "inf", "-inf", "1e999", "400-digit-int"])
def test_d2_non_finite_safe_key_is_a_config_error(tmp_path, table, key, value):
    root = _project(tmp_path, f"[{table}]\n{key} = {value}\n")
    with pytest.raises(ConfigError):
        config.load(root)


def test_d2_finite_values_still_load(tmp_path):
    root = _project(
        tmp_path, "[core]\ntranscript_limit = 7\nsummary_tokens = 100\nchars_per_token = 2.5\n")
    s = config.load(root)
    assert (s.transcript_limit, s.summary_tokens, s.chars_per_token) == (7, 100, 2.5)
    assert s.result_cap_chars == 250


def test_d2_non_finite_owner_key_is_a_config_error(tmp_path, monkeypatch):
    owner = tmp_path / "owner.toml"
    owner.write_text("[core]\nmax_agents = inf\n")
    monkeypatch.setenv(config.CONFIG_ENV, str(owner))
    with pytest.raises(ConfigError):
        config.load(None)


# --- D3 ------------------------------------------------------------------------------


def test_d3_final_denies_follow_every_allow():
    profile = sandbox.build_profile(
        [], ["/w"], ["/w/.subagent/config.toml"],
        write_allow_exact=["/w/.subagent/config.toml"], write_allow_subpaths=["/w"],
        write_deny_last=["/w/.subagent/config.toml"],
    )
    lines = profile.splitlines()
    last_allow = max(i for i, ln in enumerate(lines) if ln.startswith("(allow file-write*"))
    final = [i for i, ln in enumerate(lines)
             if ln.startswith("(deny file-write*") and "/w/.subagent/config.toml" in ln]
    assert max(final) > last_allow
    assert any(i > last_allow and "literal" in lines[i] for i in final)
    assert any(i > last_allow and "subpath" in lines[i] for i in final)
    assert lines[-2:] == ["(deny file-mount)", "(deny file-unmount)"]


def test_d3_agent_profile_puts_every_common_deny_last(tmp_path):
    ws = tmp_path / "ws"
    ws.mkdir()
    sess = tmp_path / "sess"
    (sess / "agents" / "a1").mkdir(parents=True)
    kw = sandbox.agent_profile_kwargs(
        session_root=sess, agent_id="a1", approval_socket=str(sess / "s" / "a.sock"),
        base_url=None, write_roots=[str(ws), str(sess / "agents" / "a1")],
        write_allow_subpaths=[str(ws)], workspace=ws, driver="claude",
    )
    last = set(kw["write_deny_last"])
    assert str(ws / ".subagent" / "config.toml") in last
    assert str(ws / ".codex") in last
    assert str(sess / "agents" / "a1" / "approval.key") in last


@darwin
@pytest.mark.parametrize("allow", [
    {"write_allow_subpaths": ["WS"]},
    {"write_allow_subpaths": ["WS/.subagent"]},
    {"write_allow_exact": ["WS/.subagent/config.toml"]},
])
def test_d3_live_allow_list_cannot_reopen_the_project_layer(tmp_path, allow):
    ws = tmp_path.resolve() / "ws"
    ws.mkdir()
    sess = tmp_path.resolve() / "sess"
    (sess / "agents" / "a1").mkdir(parents=True)
    extra = {k: [v.replace("WS", str(ws)) for v in vs] for k, vs in allow.items()}
    kw = sandbox.agent_profile_kwargs(
        session_root=sess, agent_id="a1", approval_socket=str(sess / "s" / "a.sock"),
        base_url=None, write_roots=[str(ws), str(sess / "agents" / "a1")],
        workspace=ws, driver="claude", **extra,
    )
    kw.pop("network_loopback_ports")
    kw.pop("network_unix_sockets")
    profile = sandbox.build_profile([], kw.pop("write_allow"), kw.pop("write_deny"), **kw)
    for cmd in ("echo x > .subagent/config.toml", "echo x > t && mv t .subagent/config.toml"):
        r = subprocess.run([sandbox.SANDBOX_EXEC, "-p", profile, "/bin/sh", "-c", cmd],
                           cwd=ws, capture_output=True, timeout=30)
        assert r.returncode != 0, r.stderr
    assert not (ws / ".subagent" / "config.toml").exists()
    ok = subprocess.run([sandbox.SANDBOX_EXEC, "-p", profile, "/bin/sh", "-c", "echo y > ok.txt"],
                        cwd=ws, capture_output=True, timeout=30)
    assert ok.returncode == 0, ok.stderr


@darwin
def test_d3_live_allow_list_cannot_reopen_an_owner_layer(tmp_path, monkeypatch):
    ws = tmp_path.resolve() / "ws"
    ws.mkdir()
    owner = ws / "owner.toml"
    owner.write_text("[core]\n")
    monkeypatch.setenv(config.CONFIG_ENV, str(owner))
    sess = tmp_path.resolve() / "sess"
    (sess / "agents" / "a1").mkdir(parents=True)
    kw = sandbox.agent_profile_kwargs(
        session_root=sess, agent_id="a1", approval_socket=str(sess / "s" / "a.sock"),
        base_url=None, write_roots=[str(ws), str(sess / "agents" / "a1")],
        write_allow_exact=[str(owner)], write_allow_subpaths=[str(ws)],
        workspace=ws, driver="claude",
    )
    kw.pop("network_loopback_ports")
    kw.pop("network_unix_sockets")
    profile = sandbox.build_profile([], kw.pop("write_allow"), kw.pop("write_deny"), **kw)
    r = subprocess.run(
        [sandbox.SANDBOX_EXEC, "-p", profile, "/bin/sh", "-c", "echo '[guard]' >> owner.toml"],
        cwd=ws, capture_output=True, timeout=30)
    assert r.returncode != 0
    assert owner.read_text() == "[core]\n"


@darwin
def test_d3_live_owner_layer_in_agent_scratch_root_stays_denied(tmp_path, monkeypatch):
    """Opus F3: owner layer inside a write_allow_subpaths / write_allow_exact root."""
    ws = tmp_path.resolve() / "ws"
    ws.mkdir()
    sess = tmp_path.resolve() / "sess"
    tmp = sess / "agents" / "a1" / "tmp"
    tmp.mkdir(parents=True)
    owner = tmp / "owner.toml"
    owner.write_text("[core]\n")
    monkeypatch.setenv(config.CONFIG_ENV, str(owner))
    for extra in ({"write_allow_subpaths": [str(tmp)]}, {"write_allow_exact": [str(owner)]}):
        kw = sandbox.agent_profile_kwargs(
            session_root=sess, agent_id="a1", approval_socket=str(sess / "s" / "a.sock"),
            base_url=None, write_roots=[str(ws)], workspace=ws, driver="claude", **extra)
        kw.pop("network_loopback_ports")
        kw.pop("network_unix_sockets")
        profile = sandbox.build_profile([], kw.pop("write_allow"), kw.pop("write_deny"), **kw)
        r = subprocess.run([sandbox.SANDBOX_EXEC, "-p", profile, "/bin/sh", "-c",
                            f"echo '[supervisor]' >> {owner}"], capture_output=True, timeout=30)
        assert r.returncode != 0, r.stderr
        assert owner.read_text() == "[core]\n"


# --- D4 ------------------------------------------------------------------------------


def test_d4_kernel_path_refuses_a_loop(tmp_path):
    loop = tmp_path / "loop"
    os.symlink(loop, loop)
    with pytest.raises(ValueError):
        config.kernel_path(loop)
    with pytest.raises(ValueError):
        config.kernel_path(loop / "child" / "x")


def test_d4_spawn_with_a_looped_project_layer_is_a_value_error(tmp_path):
    ws = tmp_path.resolve() / "ws"
    (ws / ".subagent").mkdir(parents=True)
    os.symlink("config.toml", ws / ".subagent" / "config.toml")
    sess = tmp_path.resolve() / "sess"
    (sess / "agents" / "a1").mkdir(parents=True)
    with pytest.raises(ValueError):
        sandbox.agent_profile_kwargs(
            session_root=sess, agent_id="a1", approval_socket=str(sess / "s" / "a.sock"),
            base_url=None, write_roots=[str(ws)], workspace=ws, driver="claude")


def test_d4_spawn_with_a_looped_owner_layer_is_a_value_error(tmp_path, monkeypatch):
    ws = tmp_path.resolve() / "ws"
    ws.mkdir()
    os.symlink(ws / "owner.toml", ws / "owner.toml")
    monkeypatch.setenv(config.CONFIG_ENV, str(ws / "owner.toml"))
    with pytest.raises(ValueError):
        config.owner_layers_inside(ws, [ws])


def test_d4_looped_layer_is_not_read_as_absent(tmp_path, monkeypatch):
    root = tmp_path / "proj"
    (root / ".subagent").mkdir(parents=True)
    os.symlink("config.toml", root / ".subagent" / "config.toml")
    with pytest.raises(ConfigError):
        config.load(root)
    owner = tmp_path / "owner.toml"
    os.symlink(owner, owner)
    monkeypatch.setenv(config.CONFIG_ENV, str(owner))
    with pytest.raises(ConfigError):
        config.load(None)
    with pytest.raises(ConfigError):
        config.read_config(None)
