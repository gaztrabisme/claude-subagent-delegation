"""v21-dsh: the deepseek (dsh) lane under v2's default container lane (wiki/status/v21-dsh/DESIGN.md).

Gaps the locked P4d tests leave: a dsh lane with no `isolation` key (the v2 default) runs in the
container; a login lane with no `isolation` key is refused at dispatch naming `login`, starts no
container and never falls back to the host dsh; codex and grok stay refused beside a contained dsh lane.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

import pytest

from subagent import config
from subagent.container_driver import is_container_lane
from subagent.runs import COMPLETED, FAILED, Registry, RegistryError
from subagent.telemetry.trace import Trace
from tests.conftest import KEEP_MISSING_ISOLATION, make_settings

from .conftest import (
    DSH_MODEL,
    DSH_TAG,
    FAKE_KEY,
    LANE,
    dsh_table,
    env_of,
    exec_log,
    play,
    read_trace,
    wait,
)


def go(tmp_path, settings, worktree, prompt: str = "do it"):
    reg = Registry(settings, start_reaper=False, trace=Trace(tmp_path / "trace.jsonl"))
    try:
        agent = reg.create_agent("v21", worktree, provider=LANE)
        run = wait(agent.delegate(prompt, "true"))
    finally:
        reg.shutdown()
    return run


@pytest.fixture
def no_host_dsh(monkeypatch):
    spawned: list[Any] = []

    def spawn(self, *args, **kwargs):
        spawned.append("spawn")
        raise AssertionError("host dsh spawned")

    def bridge():
        spawned.append("bridge")
        raise AssertionError("host dsh guard bridge looked up")

    monkeypatch.setattr("subagent.providers.dsh.DshProvider.spawn", spawn)
    monkeypatch.setattr("subagent.providers.dsh._bridge_bundle", bridge)
    return spawned


def implicit(**over: Any) -> dict[str, Any]:
    """A dsh lane table with no `isolation` key (the v2 default)."""
    table = dsh_table(isolation=None, **over)
    table[KEEP_MISSING_ISOLATION] = True
    return table


def test_a_dsh_lane_with_no_isolation_key_is_a_container_lane(make_lane_settings, dsh_env):
    settings = make_lane_settings(provider=implicit())
    cfg = settings.providers[LANE]
    assert "isolation" not in cfg.extra
    assert is_container_lane(cfg)


def test_a_dsh_lane_with_no_isolation_key_runs_its_worker_in_the_container(
    make_lane_settings, dsh_env, tmp_path, worktree, proxy, no_host_dsh
):
    play(dsh_env, "success")
    run = go(tmp_path, make_lane_settings(provider=implicit()), worktree, prompt="hello")
    assert run.state == COMPLETED, (run.state, run.error)
    (call,) = dsh_env.worker_runs()
    assert call["parsed"]["image"] == DSH_TAG
    assert call["parsed"]["command"] == ["subagent-dsh", DSH_MODEL, "hello"]
    env = env_of(call)
    assert FAKE_KEY not in json.dumps(env)
    assert env["DEEPSEEK_API_KEY"] == proxy.calls[0]["token"]
    (pcall,) = proxy.calls
    (route,) = pcall["routes"]
    assert route.name == "deepseek"
    assert no_host_dsh == []


def test_the_key_is_in_no_worker_argv_env_exec_record_or_trace(
    make_lane_settings, dsh_env, tmp_path, worktree, proxy, no_host_dsh
):
    play(dsh_env, "success")
    run = go(tmp_path, make_lane_settings(provider=implicit()), worktree)
    assert run.state == COMPLETED, (run.state, run.error)
    for call in dsh_env.worker_runs():
        assert FAKE_KEY not in json.dumps(call)
    assert FAKE_KEY not in json.dumps(exec_log(dsh_env))
    assert FAKE_KEY not in json.dumps(read_trace(tmp_path / "trace.jsonl"), default=str)


def test_a_login_dsh_lane_with_no_isolation_key_still_loads(make_lane_settings, dsh_env):
    settings = make_lane_settings(provider=implicit(auth="login", api_key_env=None,
                                                    base_url=None))
    assert settings.providers[LANE].extra.get("auth") == "login"


def test_a_login_dsh_lane_on_the_container_is_refused_naming_login_before_any_container(
    make_lane_settings, dsh_env, tmp_path, worktree, proxy, no_host_dsh
):
    play(dsh_env, "success")
    settings = make_lane_settings(provider=implicit(auth="login", api_key_env=None,
                                                    base_url=None))
    try:
        run = go(tmp_path, settings, worktree)
    except RegistryError as exc:  # refused at create_agent: also fine
        assert "login" in str(exc).lower()
    else:
        assert run.state == FAILED
        assert "login" in str(run.error).lower(), run.error
        assert "no_base_url" not in str(run.error), run.error
    assert dsh_env.worker_runs() == []
    assert proxy.calls == []
    assert dsh_env.resources() == {"networks": [], "volumes": [], "containers": []}
    assert no_host_dsh == []


def _fake_bin(tmp_path: Path, name: str) -> str:
    path = tmp_path / "bin" / name
    path.parent.mkdir(exist_ok=True)
    path.write_text(f"#!{sys.executable}\nimport sys\nsys.exit(0)\n")
    path.chmod(0o755)
    return str(path)


@pytest.mark.uncontained_refusal
@pytest.mark.parametrize("isolation", [None, "host", "container"])
@pytest.mark.parametrize("driver", ["codex", "grok"])
def test_codex_and_grok_stay_refused_beside_a_contained_dsh_lane(tmp_path, monkeypatch,
                                                                 driver, isolation):
    if driver == "codex" and isolation == "container":
        pytest.skip("v2.1 login lanes accept an explicit container codex lane; "
                    "pinned by tests/v21_login/test_codex_lane.py::test_explicit_container_codex_is_accepted")
    monkeypatch.setenv("P4D_DEEPSEEK_KEY", FAKE_KEY)
    other = {"driver": driver, "binary": _fake_bin(tmp_path, driver)}
    if isolation is not None:
        other["isolation"] = isolation
    dsh = dsh_table()
    try:
        settings = make_settings(tmp_path, providers={"deepseek": dsh, driver: other})
    except config.ConfigError as exc:
        assert driver in str(exc) or "isolation" in str(exc)
        return
    assert is_container_lane(settings.providers["deepseek"])
    reg = Registry(settings, start_reaper=False)
    try:
        with pytest.raises(RegistryError):
            reg.create_agent("t", tmp_path, provider=driver, fallback="none")
    finally:
        reg.shutdown()


def test_a_harness_refusal_starts_no_container_or_proxy(
    make_lane_settings, dsh_env, tmp_path, worktree, proxy, no_host_dsh
):
    """Review finding (DeepSeek): argv and route are built before any slot resource, so a
    model the entry script would refuse fails the run with nothing started."""
    play(dsh_env, "success")
    run = go(tmp_path, make_lane_settings(provider=implicit(model="bad model")), worktree)
    assert run.state == FAILED
    assert "model" in str(run.error), run.error
    assert dsh_env.worker_runs() == []
    assert proxy.calls == []
    assert dsh_env.resources() == {"networks": [], "volumes": [], "containers": []}
    assert no_host_dsh == []


def test_an_explicit_container_lane_with_a_bad_model_is_a_config_error(tmp_path, monkeypatch):
    monkeypatch.setenv("P4D_DEEPSEEK_KEY", FAKE_KEY)
    with pytest.raises(config.ConfigError, match="model"):
        make_settings(tmp_path, providers={"ds": dsh_table(model="deep seek")})
