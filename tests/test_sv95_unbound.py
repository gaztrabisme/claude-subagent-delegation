"""SV-95 Unbound probe (locked tests).

Two defects the Unbound review pointed at, both fail-closed and both reachable only by the
owner (or a process outside the worker sandbox), never by a sandboxed worker:

U5. A workspace whose absolute path is just under PATH_MAX makes the `.subagent` directory
    impossible to create; the spawn dies with a raw OSError instead of a refusal that names
    the workspace (same ValueError family as the other workspace-state refusals).
U7. A layer that exists but cannot be read (chmod 000, an ELOOP link) is silently treated as
    empty, so the policy the owner put in it quietly does not apply. A missing layer is still
    empty; an unreadable one is refused.
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from subagent import config, sandbox
from subagent.config import ConfigError

needs_user = pytest.mark.skipif(os.geteuid() == 0, reason="root ignores file modes")


@pytest.fixture
def long_workspace(tmp_path):
    """A real directory whose absolute path is 6 bytes under PATH_MAX, so it exists but
    `<workspace>/.subagent` (9 bytes more) does not fit. Removed deepest-first through
    directory descriptors, which a path-based cleanup cannot do."""
    names, ws = _long_workspace(tmp_path)
    yield ws
    for depth in range(len(names), 0, -1):
        fd = os.open(tmp_path, os.O_RDONLY)
        try:
            for name in names[: depth - 1]:
                nfd = os.open(name, os.O_RDONLY, dir_fd=fd)
                os.close(fd)
                fd = nfd
            os.rmdir(names[depth - 1], dir_fd=fd)
        finally:
            os.close(fd)


def _long_workspace(tmp_path: Path) -> tuple[list[str], Path]:
    limit = os.pathconf(tmp_path, "PC_PATH_MAX")
    fd = os.open(tmp_path, os.O_RDONLY)
    current = tmp_path.resolve()
    names: list[str] = []
    try:
        while len(str(current)) < limit - 6:
            name = "d" * min(200, max(1, limit - 6 - len(str(current)) - 1))
            os.mkdir(name, dir_fd=fd)
            names.append(name)
            nfd = os.open(name, os.O_RDONLY, dir_fd=fd)
            os.close(fd)
            fd = nfd
            current = current / name
    finally:
        os.close(fd)
    assert len(str(current)) == limit - 6
    return names, current


# U5
def test_sv95_unbound_overlong_workspace_is_refused_by_name(long_workspace):
    ws = long_workspace
    with pytest.raises(ValueError, match="workspace"):
        sandbox.prepare_workspace_state_dir(ws)


def test_sv95_unbound_control_ordinary_workspace_gets_a_state_dir(tmp_path):
    sandbox.prepare_workspace_state_dir(tmp_path)
    assert (tmp_path / ".subagent").is_dir()


# U7
@needs_user
@pytest.mark.parametrize("which", ["owner", "project"])
def test_sv95_unbound_unreadable_layer_is_refused_not_ignored(tmp_path, monkeypatch, which):
    monkeypatch.delenv(config.CONFIG_ENV, raising=False)
    if which == "owner":
        layer = tmp_path / "owner.toml"
        layer.write_text("[core]\ntranscript_limit = 5\n")
        layer.chmod(0)
        with pytest.raises(ConfigError, match="owner.toml"):
            config.read_config(extra=layer)
    else:
        (tmp_path / ".subagent").mkdir()
        layer = tmp_path / ".subagent" / "config.toml"
        layer.write_text("[loop]\ntest_output_cap = 7\n")
        layer.chmod(0)
        with pytest.raises(ConfigError, match="config.toml"):
            config.read_config(tmp_path)
    layer.chmod(0o600)


def test_sv95_unbound_control_absent_and_readable_layers_still_load(tmp_path, monkeypatch):
    monkeypatch.delenv(config.CONFIG_ENV, raising=False)
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg-none"))
    assert config.read_config(tmp_path) == {}
    (tmp_path / ".subagent").mkdir()
    (tmp_path / ".subagent" / "config.toml").write_text("[loop]\ntest_output_cap = 7\n")
    assert config.read_config(tmp_path)["loop"]["test_output_cap"] == 7
    assert config._read(tmp_path / "missing" / "x.toml") == {}
    (tmp_path / "plain").write_text("x")
    assert config._read(tmp_path / "plain" / "x.toml") == {}
