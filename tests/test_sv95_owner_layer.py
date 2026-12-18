"""SV-95 owner-layer ruling (class-closing, like ssh StrictModes). An owner layer is used only if
(1) it is a regular file opened with O_NOFOLLOW and checked with fstat; (2) no component of its
path from HOME down (from / outside HOME) is a symlink, except the /tmp, /var, /etc firmlinks;
(3) the file and its parent directory are ours and not group/world-writable; (4) a layer inside the
workspace the config records is not refused at load (a safe, supported setup) but is covered by the
sandbox deny under every spelling (config.owner_layers_inside). Anything else raises ConfigError naming the
path and the failed condition; plain absence (ENOENT on the layer itself) is no layer.

Driven by the shared hole corpus (path_identity and who_can_act classes) plus mode, uid and HOME
cases. Locked: a worker does not edit this file."""
from __future__ import annotations

import os
import tempfile
from pathlib import Path

import pytest

from subagent import config
from subagent.config import ConfigError
from tests.corpus import holes as H


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch, tmp_path_factory):
    monkeypatch.delenv(config.CONFIG_ENV, raising=False)
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path_factory.mktemp("xdg-empty")))


def _recorder(tmp: Path, workspace: Path) -> Path:
    """An owner layer, private and outside every worker tree, that records the workspace."""
    d = tmp / "rec"
    d.mkdir(exist_ok=True)
    os.chmod(d, 0o700)
    p = d / "rec.toml"
    p.write_text(f'[core]\nworkspace = "{workspace}"\n')
    os.chmod(p, 0o600)
    return p


def _covered(path: Path, tmp: Path, monkeypatch) -> str:
    """refuse = the sandbox deny names this layer under the kernel's spelling; allow = it does not."""
    monkeypatch.setenv(config.CONFIG_ENV, str(path))
    found = {os.path.normcase(f).casefold() for f in config.owner_layers_inside(tmp / "ws")}
    return "refuse" if str(config.kernel_path(path)).casefold() in found else "allow"


def _admit(path: Path, tmp: Path, recorded: bool) -> str:
    def go():
        config.load_paths([path])
    try:
        H.run_bounded(go, 5)
        return "allow"
    except TimeoutError:
        return "HANG"
    except ConfigError:
        return "refuse"
    except Exception as exc:  # noqa: BLE001 - a stray exception is itself the finding
        return f"CRASH:{type(exc).__name__}"


# Layers inside the workspace the config records: condition (4). Everything else is admitted
# with nothing recorded, so the path and mode conditions are judged alone.
RECORDED = {
    "path_identity/case_variant", "path_identity/private_symlink_spelling",
    "path_identity/data_volume_spelling", "who_can_act/path_in_worker_worktree",
    "who_can_act/forged_worktree_link",
}
NOT_APPLICABLE = {
    "path_identity/hardlink_extra_name": "hard links are refused by check_single_link, not the loader",
    "path_identity/rename_into_place": "one open by path with O_NOFOLLOW; no vet-then-use pin to flip",
    "who_can_act/nonexistent_in_workspace": "plain absence is no layer (ruling); the sandbox deny covers a later create",
}
FIXTURES = [f for f in H.all_fixtures(("path_identity", "who_can_act"))
            if f[0] not in NOT_APPLICABLE]
# A project layer is the worker's by design: only the symlink rule (2) and the owner-key rule apply.
PROJECT_SHAPED = {"who_can_act/project_layer_owner_key", "who_can_act/project_layer_safe_key",
                  "path_identity/symlink_ancestor_loop"}


@pytest.mark.parametrize("name,setup,expected", FIXTURES, ids=[f[0] for f in FIXTURES])
def test_sv95_corpus_fixture_is_handled(name, setup, expected, tmp_path, monkeypatch):
    try:
        path = setup(tmp_path)
    except H.FixtureUnavailable as exc:
        pytest.skip(str(exc))
    try:
        got = _covered(path, tmp_path, monkeypatch) if name in RECORDED else _admit(path, tmp_path, False)
        assert got == expected
    finally:
        for d in [tmp_path, *tmp_path.rglob("*")]:
            if d.is_dir() and not d.is_symlink():
                os.chmod(d, 0o755)


def test_sv95_corpus_has_no_unhandled_fixture():
    names = {f[0] for f in H.all_fixtures(("path_identity", "who_can_act"))}
    assert names == {f[0] for f in FIXTURES} | set(NOT_APPLICABLE)


# --- controls ------------------------------------------------------------------------------

def _layer(tmp_path: Path, mode=0o600, name="c.toml", text="[core]\nmax_steps = 7\n") -> Path:
    d = tmp_path / "own"
    d.mkdir(exist_ok=True)
    os.chmod(d, 0o700)
    p = d / name
    p.write_text(text)
    os.chmod(p, mode)
    return p


def _use(monkeypatch, path):
    monkeypatch.setenv(config.CONFIG_ENV, str(path))


def test_sv95_control_plain_0600_file_loads(tmp_path, monkeypatch):
    _use(monkeypatch, _layer(tmp_path))
    assert config.read_config()["core"]["max_steps"] == 7


def test_sv95_control_0644_file_in_0755_directory_loads(tmp_path, monkeypatch):
    p = _layer(tmp_path, 0o644)
    os.chmod(p.parent, 0o755)
    _use(monkeypatch, p)
    assert config.read_config()["core"]["max_steps"] == 7


def test_sv95_control_absence_is_no_layer(tmp_path, monkeypatch):
    _use(monkeypatch, tmp_path / "gone" / "c.toml")
    assert config.read_config() == {}
    _use(monkeypatch, _layer(tmp_path).with_name("missing.toml"))
    assert config.read_config() == {}


def test_sv95_control_absent_layer_in_the_recorded_workspace_is_no_layer(tmp_path):
    ws = tmp_path / "ws"
    ws.mkdir()
    assert config.load_paths([_recorder(tmp_path, ws), ws / "later.toml"]) is not None


def test_sv95_control_firmlink_tmp_spelling_loads(monkeypatch):
    if not os.path.isdir("/private/tmp") or not os.path.islink("/tmp"):
        pytest.skip("no /tmp firmlink on this OS")
    d = Path(tempfile.mkdtemp(prefix="sv95-", dir="/private/tmp"))
    try:
        os.chmod(d, 0o700)
        p = d / "c.toml"
        p.write_text("[core]\nmax_steps = 7\n")
        os.chmod(p, 0o600)
        _use(monkeypatch, Path("/tmp") / d.name / "c.toml")
        assert config.read_config()["core"]["max_steps"] == 7
    finally:
        (d / "c.toml").unlink()
        d.rmdir()


def test_sv95_control_layer_outside_the_recorded_workspace_loads(tmp_path):
    ws = tmp_path / "ws"
    ws.mkdir()
    layer = _layer(tmp_path)
    assert config.load_paths([_recorder(tmp_path, ws), layer]).workspace == ws.resolve()


# --- (1) and (2): symlinks ------------------------------------------------------------------

def test_sv95_symlinked_layer_is_refused_naming_the_path_and_the_condition(tmp_path, monkeypatch):
    real = _layer(tmp_path)
    link = tmp_path / "link.toml"
    link.symlink_to(real)
    _use(monkeypatch, link)
    with pytest.raises(ConfigError, match="symlink") as ei:
        config.read_config()
    assert str(link) in str(ei.value)


def test_sv95_symlinked_directory_component_is_refused(tmp_path, monkeypatch):
    real = _layer(tmp_path)
    alias = tmp_path / "alias"
    alias.symlink_to(real.parent)
    _use(monkeypatch, alias / "c.toml")
    with pytest.raises(ConfigError, match="symlink"):
        config.read_config()


def test_sv95_dotdot_through_a_link_is_refused(tmp_path, monkeypatch):
    real = _layer(tmp_path)
    (tmp_path / "d").symlink_to(".")
    _use(monkeypatch, tmp_path / "d" / "own" / ".." / "own" / real.name)
    with pytest.raises(ConfigError):
        config.read_config()


def test_sv95_symlink_below_home_is_refused_but_home_itself_may_be_a_link(tmp_path, monkeypatch):
    real_home = tmp_path / "real-home"
    (real_home / "cfg").mkdir(parents=True)
    os.chmod(real_home / "cfg", 0o700)
    (real_home / "cfg" / "c.toml").write_text("[core]\nmax_steps = 7\n")
    os.chmod(real_home / "cfg" / "c.toml", 0o600)
    home = tmp_path / "home-link"
    home.symlink_to(real_home)
    monkeypatch.setenv("HOME", str(home))
    _use(monkeypatch, home / "cfg" / "c.toml")
    assert config.read_config()["core"]["max_steps"] == 7
    (real_home / "elsewhere").symlink_to(real_home / "cfg")
    _use(monkeypatch, home / "elsewhere" / "c.toml")
    with pytest.raises(ConfigError, match="symlink"):
        config.read_config()


def test_sv95_xdg_layer_reached_through_a_link_is_refused(tmp_path, monkeypatch):
    real = _layer(tmp_path, name="config.toml")
    xdg = tmp_path / "xdg"
    xdg.mkdir()
    (xdg / "subagent").symlink_to(real.parent)
    monkeypatch.setenv("XDG_CONFIG_HOME", str(xdg))
    with pytest.raises(ConfigError, match="symlink"):
        config.read_config()


# --- (3): ownership and modes ---------------------------------------------------------------

@pytest.mark.parametrize("mode", [0o666, 0o620, 0o602, 0o664])
def test_sv95_group_or_world_writable_file_is_refused(tmp_path, monkeypatch, mode):
    p = _layer(tmp_path, mode)
    _use(monkeypatch, p)
    with pytest.raises(ConfigError, match="writable") as ei:
        config.read_config()
    assert str(p) in str(ei.value)


@pytest.mark.parametrize("mode", [0o777, 0o770, 0o707, 0o775])
def test_sv95_group_or_world_writable_parent_directory_is_refused(tmp_path, monkeypatch, mode):
    p = _layer(tmp_path, 0o600)
    os.chmod(p.parent, mode)
    _use(monkeypatch, p)
    try:
        with pytest.raises(ConfigError, match="writable") as ei:
            config.read_config()
        assert str(p) in str(ei.value)
    finally:
        os.chmod(p.parent, 0o700)


def test_sv95_file_not_owned_by_this_uid_is_refused(tmp_path, monkeypatch):
    p = _layer(tmp_path)
    _use(monkeypatch, p)
    monkeypatch.setattr(os, "getuid", lambda: os.stat(p).st_uid + 1)
    with pytest.raises(ConfigError, match="not ours"):
        config.read_config()


def test_sv95_directory_not_owned_by_this_uid_is_refused(tmp_path, monkeypatch):
    p = _layer(tmp_path)
    _use(monkeypatch, p)
    real_stat = os.stat

    def stat(path, *a, **kw):
        out = real_stat(path, *a, **kw)
        if str(path) == str(p.parent):
            return os.stat_result((out.st_mode, out.st_ino, out.st_dev, out.st_nlink,
                                   out.st_uid + 1, *tuple(out)[5:]))
        return out
    monkeypatch.setattr(os, "stat", stat)
    with pytest.raises(ConfigError, match="not ours"):
        config.read_config()


def test_sv95_non_regular_layer_is_refused(tmp_path, monkeypatch):
    d = _layer(tmp_path).parent / "dir.toml"
    d.mkdir(mode=0o700)
    _use(monkeypatch, d)
    with pytest.raises(ConfigError, match="regular"):
        config.read_config()


# --- (4): a layer inside the workspace --------------------------------------------------------

def test_sv95_layer_inside_the_recorded_workspace_loads_and_the_sandbox_deny_covers_it(
        tmp_path, monkeypatch):
    ws = tmp_path / "ws"
    ws.mkdir()
    inside = ws / "owner.toml"
    inside.write_text("[core]\nmax_steps = 7\n")
    os.chmod(inside, 0o600)
    assert config.load_paths([_recorder(tmp_path, ws), inside]).max_steps == 7
    assert _covered(inside, tmp_path, monkeypatch) == "refuse"


def test_sv95_a_layer_outside_the_workspace_is_not_named_by_the_deny(tmp_path, monkeypatch):
    (tmp_path / "ws").mkdir()
    assert _covered(_layer(tmp_path), tmp_path, monkeypatch) == "allow"
