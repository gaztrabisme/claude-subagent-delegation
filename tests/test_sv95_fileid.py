"""SV-95 file-identity CHECK (locked tests).

The owner config layers kept inside a worker's write roots are write-denied by the path
the kernel sees (symlinks, `/tmp`, firmlinks and letter case resolved), whether or not the
file exists yet. A layer with a second hard link refuses the spawn. The loader never blocks
on, or reads without end from, a layer that is not a small regular file.

Every attack test has a control that shows the same harness still allows the harmless case,
so a change that refuses everything does not pass.
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

from subagent import config, sandbox
from subagent.config import ConfigError

DARWIN = sys.platform == "darwin" and Path(sandbox.SANDBOX_EXEC).exists()


def _kwargs(tmp_path: Path, ws: Path) -> dict:
    session = tmp_path / "sess"
    (session / "agents" / "a1").mkdir(parents=True, exist_ok=True)
    return sandbox.agent_profile_kwargs(
        session_root=session, agent_id="a1", approval_socket=str(session / "s" / "a.sock"),
        base_url=None, write_roots=[str(ws), str(session / "agents" / "a1")], workspace=ws,
        driver="claude")


def _denied(tmp_path: Path, ws: Path) -> list[Path]:
    return [Path(p) for p in _kwargs(tmp_path, ws)["write_deny"]]


def _run(tmp_path: Path, ws: Path, cmd: str) -> int:
    kw = _kwargs(tmp_path, ws)
    kw.pop("network_loopback_ports")
    kw.pop("network_unix_sockets")
    profile = sandbox.build_profile([], kw.pop("write_allow"), kw.pop("write_deny"), **kw)
    return subprocess.run([sandbox.SANDBOX_EXEC, "-p", profile, "/bin/sh", "-c", cmd],
                          cwd=ws, capture_output=True, timeout=30).returncode


@pytest.fixture
def ws(tmp_path, monkeypatch) -> Path:
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg-outside"))
    monkeypatch.delenv(config.CONFIG_ENV, raising=False)
    path = (tmp_path / "ws").resolve()
    path.mkdir()
    return path


def _absent_layer(tmp_path: Path, ws: Path, monkeypatch, which: str) -> Path:
    if which == "subagent_config":
        layer = ws / "owner.toml"
        monkeypatch.setenv(config.CONFIG_ENV, str(layer))
    elif which == "xdg":
        layer = ws / "xdg" / "subagent" / "config.toml"
        monkeypatch.setenv("XDG_CONFIG_HOME", str(ws / "xdg"))
    else:  # inside another write root (the agent's own directory), not the workspace
        layer = tmp_path / "sess" / "agents" / "a1" / "owner.toml"
        monkeypatch.setenv(config.CONFIG_ENV, str(layer))
    return layer


# B1: an owner layer named inside a write root but absent at spawn
@pytest.mark.parametrize("which", ["subagent_config", "xdg", "agent_dir"])
def test_sv95_absent_owner_layer_inside_a_write_root_is_denied(tmp_path, ws, monkeypatch, which):
    layer = _absent_layer(tmp_path, ws, monkeypatch, which)
    layer.parent.mkdir(parents=True, exist_ok=True)
    assert not layer.exists()
    assert layer in _denied(tmp_path, ws)


def test_sv95_control_denies_are_scoped_to_layers_inside_write_roots(tmp_path, ws, monkeypatch):
    outside = tmp_path / "elsewhere" / "owner.toml"
    monkeypatch.setenv(config.CONFIG_ENV, str(outside))
    denied = _denied(tmp_path, ws)
    assert outside not in denied
    assert ws / ".subagent" / "config.toml" in denied


@pytest.mark.skipif(not DARWIN, reason="needs macOS sandbox-exec")
@pytest.mark.parametrize("which", ["subagent_config", "xdg"])
def test_sv95_seatbelt_blocks_creating_an_absent_owner_layer(tmp_path, ws, monkeypatch, which):
    layer = _absent_layer(tmp_path, ws, monkeypatch, which)
    layer.parent.mkdir(parents=True, exist_ok=True)
    rel = layer.relative_to(ws)
    assert _run(tmp_path, ws, f"echo '[guard]' > '{rel}'") != 0
    assert not layer.exists()
    # control: the same profile still lets the worker write another file
    assert _run(tmp_path, ws, "echo ok > ok.txt") == 0
    assert (ws / "ok.txt").read_text() == "ok\n"


# B2, B3: the owner layer spelled through a firmlink or another letter case
@pytest.mark.skipif(not DARWIN, reason="firmlinks and case-insensitive APFS are macOS")
@pytest.mark.parametrize("present", [True, False], ids=["present", "absent"])
@pytest.mark.parametrize("spell", ["firmlink", "case"])
def test_sv95_owner_layer_alias_spelling_is_denied_live(tmp_path, ws, monkeypatch, spell, present):
    owner = ws / "owner.toml"
    if present:
        owner.write_text("[core]\nmax_steps = 5\n")
    if spell == "firmlink":
        base = Path("/System/Volumes/Data" + str(ws))
    else:
        base = ws.parent / ws.name.upper()
    if not base.exists():
        pytest.skip("this volume has no such alias for the workspace")
    monkeypatch.setenv(config.CONFIG_ENV, str(base / "owner.toml"))
    assert _run(tmp_path, ws, "echo '[guard]' >> owner.toml") != 0
    if present:
        assert owner.read_text() == "[core]\nmax_steps = 5\n"
    else:
        assert not owner.exists()
    # control: another file in the workspace is still writable under the same profile
    assert _run(tmp_path, ws, "echo ok > ok.txt") == 0


@pytest.mark.skipif(not DARWIN, reason="firmlinks and case-insensitive APFS are macOS")
@pytest.mark.parametrize("spell", ["firmlink", "case"])
def test_sv95_alias_spelling_puts_the_kernel_path_in_the_deny_list(tmp_path, ws, monkeypatch, spell):
    if spell == "firmlink":
        base = Path("/System/Volumes/Data" + str(ws))
    else:
        base = ws.parent / ws.name.upper()
    if not base.exists():
        pytest.skip("this volume has no such alias for the workspace")
    monkeypatch.setenv(config.CONFIG_ENV, str(base / "owner.toml"))
    assert ws / "owner.toml" in _denied(tmp_path, ws)


# B4: a hard link made before the deny existed
def _linked(tmp_path: Path, ws: Path, monkeypatch, which: str) -> Path:
    if which == "project":
        (ws / ".subagent").mkdir()
        layer = ws / ".subagent" / "config.toml"
    elif which == "owner":
        layer = ws / "owner.toml"
        monkeypatch.setenv(config.CONFIG_ENV, str(layer))
    else:
        layer = _absent_layer(tmp_path, ws, monkeypatch, "agent_dir")
        layer.parent.mkdir(parents=True, exist_ok=True)
    layer.write_text("[core]\nsummary_tokens = 1\n")
    return layer


@pytest.mark.parametrize("which", ["owner", "project", "agent_dir"])
def test_sv95_layer_with_a_second_hard_link_refuses_the_spawn(tmp_path, ws, monkeypatch, which):
    layer = _linked(tmp_path, ws, monkeypatch, which)
    os.link(layer, ws / ".h")
    with pytest.raises(ValueError, match="hard link"):
        _kwargs(tmp_path, ws)


@pytest.mark.parametrize("which", ["owner", "project", "agent_dir"])
def test_sv95_control_single_link_layers_spawn_normally(tmp_path, ws, monkeypatch, which):
    layer = _linked(tmp_path, ws, monkeypatch, which)
    assert layer.stat().st_nlink == 1
    assert _kwargs(tmp_path, ws)["write_deny"]


def test_sv95_control_unrelated_hard_links_and_outside_layers_do_not_refuse(
        tmp_path, ws, monkeypatch):
    (ws / "a.txt").write_text("x")
    os.link(ws / "a.txt", ws / "b.txt")
    outside = tmp_path / "elsewhere" / "owner.toml"
    outside.parent.mkdir()
    outside.write_text("[core]\nmax_steps = 5\n")
    os.link(outside, tmp_path / "elsewhere" / "owner-copy.toml")
    monkeypatch.setenv(config.CONFIG_ENV, str(outside))
    assert _kwargs(tmp_path, ws)["write_deny"]


# B5: a FIFO, a device or an endless file as a layer must not block or exhaust the loader
_LOAD = ("import sys; from pathlib import Path; from subagent import config\n"
         "try:\n"
         " if sys.argv[2] == 'load': config.load(project_root=Path(sys.argv[1]))\n"
         " else: config.read_config(Path(sys.argv[1]))\n"
         "except config.ConfigError as e: print('refused', e); sys.exit(3)\n")


def _loader(root: Path, entry: str, env: dict[str, str]) -> subprocess.CompletedProcess:
    return subprocess.run([sys.executable, "-c", _LOAD, str(root), entry], capture_output=True,
                          text=True, timeout=20, stdin=subprocess.DEVNULL, env=env)


def _clean_env(tmp_path: Path) -> dict[str, str]:
    env = {**os.environ, "XDG_CONFIG_HOME": str(tmp_path / "xdg-outside")}
    env.pop(config.CONFIG_ENV, None)
    return env


@pytest.mark.parametrize("entry", ["load", "read_config"])
@pytest.mark.parametrize("kind", ["fifo", "devzero"])
def test_sv95_non_regular_project_layer_is_refused_without_blocking(tmp_path, kind, entry):
    root = tmp_path / "ws" / "sub"
    (root / ".subagent").mkdir(parents=True)
    layer = root / ".subagent" / "config.toml"
    if kind == "fifo":
        os.mkfifo(layer)
    else:
        layer.symlink_to("/dev/zero")
    out = _loader(root, entry, _clean_env(tmp_path))
    assert out.returncode == 3 and "regular file" in out.stdout


def test_sv95_non_regular_owner_layer_is_refused_without_blocking(tmp_path):
    root = tmp_path / "p"
    root.mkdir()
    fifo = tmp_path / "owner.toml"
    os.mkfifo(fifo)
    out = _loader(root, "load", {**_clean_env(tmp_path), config.CONFIG_ENV: str(fifo)})
    assert out.returncode == 3 and "regular file" in out.stdout


def test_sv95_oversize_layer_is_refused_and_a_large_valid_one_loads(tmp_path):
    root = tmp_path / "p"
    (root / ".subagent").mkdir(parents=True)
    layer = root / ".subagent" / "config.toml"
    layer.write_text("[core]\nsummary_tokens = 11\n" + "# pad\n" * 20_000)  # about 120 KB
    assert _loader(root, "load", _clean_env(tmp_path)).returncode == 0
    layer.write_text("[core]\nsummary_tokens = 11\n" + "# pad\n" * 400_000)  # about 2.4 MB
    out = _loader(root, "load", _clean_env(tmp_path))
    assert out.returncode == 3 and "larger" in out.stdout


def test_sv95_control_regular_layers_load_and_a_symlinked_owner_layer_is_refused(tmp_path, monkeypatch):
    real = tmp_path / "dotfiles" / "subagent.toml"
    real.parent.mkdir()
    real.write_text("[core]\nmax_steps = 7\n")
    xdg = tmp_path / "xdg"
    (xdg / "subagent").mkdir(parents=True)
    (xdg / "subagent" / "config.toml").symlink_to(real)
    monkeypatch.setenv("XDG_CONFIG_HOME", str(xdg))
    monkeypatch.delenv(config.CONFIG_ENV, raising=False)
    with pytest.raises(ConfigError, match="symlink"):
        config.read_config()
    (xdg / "subagent" / "config.toml").unlink()
    (xdg / "subagent" / "config.toml").write_text("[core]\nmax_steps = 7\n")
    os.chmod(xdg / "subagent" / "config.toml", 0o600)
    assert config.read_config()["core"]["max_steps"] == 7
    root = tmp_path / "p"
    (root / ".subagent").mkdir(parents=True)
    (root / ".subagent" / "config.toml").write_text("[core]\nsummary_tokens = 11\n")
    assert config.read_config(root)["core"]["summary_tokens"] == 11
    (root / ".subagent" / "config.toml").write_text("[core]\nmax_steps = 1\n")
    with pytest.raises(ConfigError, match="max_steps"):
        config.load(project_root=root)
    assert config.read_config(tmp_path / "no-such-root")["core"]["max_steps"] == 7


def test_sv95_control_absent_owner_layer_loads_as_empty(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "none"))
    monkeypatch.setenv(config.CONFIG_ENV, str(tmp_path / "gone.toml"))
    assert config.read_config() == {}
