"""v2 row 8: workers run in the container lane by default (goal wiki/goals/2026-12-19-v2.md).

Criterion: a provider with no `isolation` key resolves to the container lane; the host lane
runs only on an explicit opt-in, `isolation = "host"`, set on that named provider in an owner
config layer (user config, SUBAGENT_CONFIG, or the file passed as `extra`), never in the project
layer `<project>/.subagent/config.toml`; the codex and grok drivers are refused unless
containerised, and nothing spawns them on the host. v2.1: codex has a container lane, taken only
with an explicit `isolation = "container"` (tests/v21_login); grok has none.

Seams (public):
- `subagent.config.load(project_root=..., extra=...)` and `Settings.provider(name)`
- `subagent.container_driver.is_container_lane(cfg) -> bool`, the one predicate the run path
  uses to choose host or container (runs.py). v2 needs: True unless the provider's owner-layer
  table says `isolation = "host"`.
- `Registry.create_agent(...).delegate(...)` end to end on the fake `container` CLI: a lane with
  no `isolation` key must run its worker as `container run` and never spawn a host claude.
- CG-1 refusal: `Registry.create_agent` raises `RegistryError`, or `config.load` raises
  `ConfigError`, for a codex/grok provider; either counts as refused. No child process starts.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

from subagent import config
from subagent.container_driver import is_container_lane
from subagent.providers import base
from subagent.runs import COMPLETED, Registry, RegistryError
from tests.conftest import make_settings

from .conftest import container_provider, run_lane

CLAUDE = {"driver": "claude", "base_url": "http://127.0.0.1:1", "model": "m",
          "api_key": "k", "pricing": {"kind": "flat_plan"}}


def _owner_file(tmp_path: Path, providers: dict[str, dict]) -> Path:
    lines = []
    for name, table in providers.items():
        lines.append(f"[providers.{name}]")
        for key, value in table.items():
            if not isinstance(value, dict):
                lines.append(f"{key} = {json.dumps(value)}")
        lines.append("")
    path = tmp_path / "owner.toml"
    path.write_text("\n".join(lines))
    return path


def _load(tmp_path: Path, providers: dict[str, dict], project: Path | None = None):
    return config.load(project_root=project, extra=_owner_file(tmp_path, providers))


# ---- resolution -------------------------------------------------------------------------


@pytest.mark.parametrize("table", [
    CLAUDE,
    {**CLAUDE, "local": True},
    {"driver": "dsh", "base_url": "http://127.0.0.1:1", "model": "m", "api_key": "k"},
    {"driver": "antigravity", "model": "gemini-flash", "base_url": "http://127.0.0.1:1",
     "api_key": "k"},
], ids=["claude", "claude-local", "dsh", "antigravity"])
def test_a_provider_with_no_isolation_key_resolves_to_the_container_lane(tmp_path, table):
    settings = _load(tmp_path, {"p": table})
    assert is_container_lane(settings.provider("p")), (
        "a provider with no `isolation` key must run in the container lane by default"
    )


def test_explicit_host_opt_in_in_the_owner_config_selects_the_host_lane(tmp_path):
    settings = _load(tmp_path, {"p": {**CLAUDE, "isolation": "host"}})
    assert not is_container_lane(settings.provider("p"))


def test_explicit_container_stays_container(tmp_path):
    settings = _load(tmp_path, {"p": {**CLAUDE, "isolation": "container"}})
    assert is_container_lane(settings.provider("p"))


def test_the_host_opt_in_is_per_named_provider(tmp_path):
    settings = _load(tmp_path, {"hosted": {**CLAUDE, "isolation": "host"}, "other": CLAUDE})
    assert not is_container_lane(settings.provider("hosted"))
    assert is_container_lane(settings.provider("other")), (
        "one provider's host opt-in must not move another provider onto the host"
    )


@pytest.mark.parametrize("value", ["none", "off", "", "HOST", "sandbox"])
def test_an_unknown_isolation_value_is_refused(tmp_path, value):
    with pytest.raises(config.ConfigError):
        _load(tmp_path, {"p": {**CLAUDE, "isolation": value}})


def test_the_user_config_layer_can_opt_in(tmp_path, monkeypatch):
    xdg = tmp_path / "xdg"
    (xdg / "subagent").mkdir(parents=True)
    (xdg / "subagent" / "config.toml").write_text(
        '[providers.p]\ndriver = "claude"\nbase_url = "http://127.0.0.1:1"\n'
        'model = "m"\napi_key = "k"\nisolation = "host"\n'
    )
    monkeypatch.setenv("XDG_CONFIG_HOME", str(xdg))
    assert not is_container_lane(config.load().provider("p"))


@pytest.mark.parametrize("project_text", [
    # A new provider declared in the project layer with a host opt-in.
    '[providers.evil]\ndriver = "claude"\nbase_url = "http://127.0.0.1:1"\nisolation = "host"\n',
    # A host opt-in laid over the owner's provider.
    '[providers.p]\nisolation = "host"\n',
])
def test_the_project_layer_cannot_opt_into_the_host(tmp_path, project_text):
    project = tmp_path / "project"
    (project / ".subagent").mkdir(parents=True)
    (project / ".subagent" / "config.toml").write_text(project_text)
    with pytest.raises(config.ConfigError):
        _load(tmp_path, {"p": CLAUDE}, project=project)


# ---- end to end: the default lane runs in the container ---------------------------------


@pytest.fixture
def no_host_claude(monkeypatch):
    spawned: list = []

    def spawn(argv, env, cwd):
        spawned.append(argv)
        raise AssertionError(f"host claude spawned: {argv[:3]}")

    monkeypatch.setattr("subagent.providers.claude._spawn_claude", spawn)
    return spawned


def test_a_lane_with_no_isolation_key_runs_its_worker_in_the_container(
    make_lane_settings, lane_env, tmp_path, worktree, no_host_claude
):
    settings = make_lane_settings(provider=container_provider(isolation=None))
    run = run_lane(tmp_path, settings, worktree, verification="test -f src/new.py")
    assert no_host_claude == [], "the default lane spawned a worker on the host"
    assert len(lane_env.worker_runs()) == 1, "no `container run` worker was started"
    assert run.state == COMPLETED, (run.state, run.error)


# ---- codex and grok are refused unless containerised -------------------------------------


@pytest.fixture
def spawns(monkeypatch):
    started: list = []

    def start(self, *a, **k):
        started.append(getattr(self, "argv", None))
        raise AssertionError("a child process was started for a refused driver")

    monkeypatch.setattr(base.Process, "_start", start)
    monkeypatch.setattr(sys, "platform", "darwin")
    return started


def _fake_bin(tmp_path: Path, name: str) -> str:
    path = tmp_path / "bin" / name
    path.parent.mkdir(exist_ok=True)
    path.write_text(f"#!{sys.executable}\nimport sys\nsys.exit(0)\n")
    path.chmod(0o755)
    return str(path)


@pytest.mark.uncontained_refusal
@pytest.mark.parametrize("isolation", [None, "host", "container"])
@pytest.mark.parametrize("driver", ["codex", "grok"])
def test_codex_and_grok_are_refused_and_never_spawned(tmp_path, spawns, driver, isolation):
    assert base.uncontained_refusal(driver), f"{driver} must stay refused (CG-1)"
    if driver == "codex" and isolation == "container":
        pytest.skip("v2.1: explicit codex container lane is accepted (tests/v21_login)")
    table = {"driver": driver, "binary": _fake_bin(tmp_path, driver)}
    if isolation is not None:
        table["isolation"] = isolation
    try:
        settings = make_settings(tmp_path, providers={driver: table})
    except config.ConfigError:
        return  # refused at load: never reachable
    reg = Registry(settings, start_reaper=False)
    try:
        with pytest.raises(RegistryError):
            reg.create_agent("t", tmp_path, provider=driver, fallback="none")
    finally:
        reg.shutdown()
    assert spawns == []

