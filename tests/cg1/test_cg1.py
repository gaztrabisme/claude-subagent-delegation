"""CG-1: the codex and grok drivers are refused in code until they run in a container lane. Spec: SPEC.md. Offline."""
from __future__ import annotations

import dataclasses
import json
import sys
from datetime import UTC, datetime, timedelta
from functools import partial
from pathlib import Path
from types import SimpleNamespace

import anyio
import pytest

from subagent import cli, config, lane_status
from subagent.lane_state import LaneState
from subagent.lane_status import FILENAME, LaneStatusStore, probe_stale_lanes
from subagent.providers import base
from subagent.providers.base import ProviderConfig
from subagent.runs import FAILED, Registry, RegistryError

from ..conftest import make_settings, provider_cfg

pytestmark = pytest.mark.uncontained_refusal

CONTAINER = "container lane"
REFUSED = ("codex", "grok")
OPEN_DRIVERS = ("claude", "dsh", "antigravity")


# ---- helpers ----------------------------------------------------------------------------------------------------------


def _bin(tmp_path: Path, name: str) -> str:
    d = tmp_path / "bin"
    d.mkdir(exist_ok=True)
    p = d / name
    p.write_text(f"#!{sys.executable}\nimport sys\nsys.exit(0)\n", encoding="utf-8")
    p.chmod(0o755)
    return str(p)


def _cfg(driver: str, **extra) -> ProviderConfig:
    """A ProviderConfig of `driver`, built directly so a test can set `extra` freely."""
    return ProviderConfig(
        name=driver, driver=driver, vendor=driver, model="m",
        base_url="http://127.0.0.1:1" if driver == "claude" else None,
        extra=dict(extra),
    )


def _providers(tmp_path: Path) -> dict:
    return {
        "codex": {"driver": "codex", "binary": _bin(tmp_path, "codex")},
        "grok": {"driver": "grok", "binary": _bin(tmp_path, "grok")},
        "glm": {"driver": "claude", "vendor": "zai", "base_url": "http://127.0.0.1:1",
                "api_key": "k", "binary": _bin(tmp_path, "claude")},
    }


@pytest.fixture
def darwin(monkeypatch):
    """The RR-17 platform check passes, so only the CG-1 refusal can speak."""
    monkeypatch.setattr(sys, "platform", "darwin")


class Spawns:
    """Records every attempt to start a child process, whatever the driver."""

    def __init__(self):
        self.started: list[object] = []


@pytest.fixture
def spawns(monkeypatch):
    rec = Spawns()

    def start(self, *a, **k):
        rec.started.append(getattr(self, "argv", None))
        raise AssertionError("a child process was started for a refused driver")

    def claude_spawn(argv, env, cwd):
        rec.started.append(argv)
        raise AssertionError("a claude child was started")

    monkeypatch.setattr(base.Process, "_start", start)
    monkeypatch.setattr("subagent.providers.claude._spawn_claude", claude_spawn)
    return rec


@pytest.fixture
def env(tmp_path, darwin, spawns):
    settings = make_settings(tmp_path, providers=_providers(tmp_path), trace=str(tmp_path / "trace.jsonl"))
    reg = Registry(settings, start_reaper=False)
    yield SimpleNamespace(settings=settings, registry=reg, spawns=spawns, tmp=tmp_path)
    reg.shutdown()


def _trace(tmp_path: Path) -> list[dict]:
    path = tmp_path / "trace.jsonl"
    if not path.exists():
        return []
    return [json.loads(x) for x in path.read_text().splitlines() if x.strip()]


# ---- the constant -----------------------------------------------------------------------------------------------------


def test_the_constant_holds_exactly_codex_and_grok():
    assert getattr(base, "UNCONTAINED_REFUSED", None) == frozenset({base.DRIVER_CODEX, base.DRIVER_GROK})
    assert isinstance(base.UNCONTAINED_REFUSED, frozenset)
    assert frozenset({"codex", "grok"}) == base.UNCONTAINED_REFUSED


# ---- unavailable() ----------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("driver", REFUSED)
def test_unavailable_refuses_codex_and_grok_naming_driver_and_container(darwin, driver):
    reason = _cfg(driver).unavailable()
    assert reason, "unavailable() returned no reason for a refused driver"
    assert driver in reason and CONTAINER in reason, reason


@pytest.mark.parametrize("driver", REFUSED)
def test_unavailable_refuses_even_with_auth_login(darwin, driver):
    reason = _cfg(driver, auth="login").unavailable()
    assert reason and driver in reason and CONTAINER in reason, reason


def test_the_default_codex_provider_is_refused(darwin):
    assert CONTAINER in (provider_cfg("codex").unavailable() or "")


@pytest.mark.parametrize("driver", OPEN_DRIVERS)
def test_other_drivers_are_unaffected(darwin, driver):
    assert _cfg(driver).unavailable() is None
    assert _cfg(driver, auth="login").unavailable() is None


def test_claude_without_a_base_url_keeps_its_own_reason(darwin):
    cfg = dataclasses.replace(_cfg("claude"), base_url=None)
    reason = cfg.unavailable()
    assert reason and "no base URL" in reason and CONTAINER not in reason


@pytest.mark.parametrize("driver", REFUSED)
def test_the_refusal_follows_the_constant_not_the_name(monkeypatch, darwin, driver):
    monkeypatch.setattr(base, "UNCONTAINED_REFUSED", frozenset())
    assert _cfg(driver).unavailable() is None
    monkeypatch.setattr(base, "UNCONTAINED_REFUSED", frozenset({"claude"}))
    assert CONTAINER in (_cfg("claude").unavailable() or "")
    assert _cfg(driver).unavailable() is None


def test_the_os_boundary_refusal_still_comes_first_off_darwin_for_codex(monkeypatch):
    # grok is not a hook-guard driver, so only codex has an RR-17 reason to come first.
    monkeypatch.setattr(sys, "platform", "linux")
    reason = _cfg("codex").unavailable() or ""
    assert "RR-17" in reason, reason


def test_grok_off_darwin_is_still_refused_for_the_container_reason(monkeypatch):
    monkeypatch.setattr(sys, "platform", "linux")
    assert CONTAINER in (_cfg("grok").unavailable() or "")


@pytest.mark.parametrize("driver", REFUSED)
def test_as_dict_says_not_available(darwin, driver):
    assert _cfg(driver).as_dict()["available"] is False


@pytest.mark.parametrize("driver", OPEN_DRIVERS)
def test_as_dict_other_drivers_stay_available(darwin, driver):
    assert _cfg(driver).as_dict()["available"] is True


# ---- Registry dispatch ------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("name", REFUSED)
@pytest.mark.parametrize("fallback", ["none", "full", "local"])
def test_create_agent_on_a_refused_provider_raises_before_any_child(env, name, fallback):
    with pytest.raises(RegistryError) as err:
        env.registry.create_agent("t", env.tmp, provider=name, fallback=fallback)
    assert CONTAINER in str(err.value) and name in str(err.value)
    assert env.spawns.started == []
    assert env.registry.agents() == [], "an agent was created for a refused provider"


@pytest.mark.parametrize("name", REFUSED)
def test_select_provider_refuses(env, name):
    with pytest.raises(RegistryError, match="container lane"):
        env.registry.select_provider(name, "none")


def test_a_refused_default_provider_is_refused_with_no_provider_named(tmp_path, darwin, spawns):
    settings = make_settings(tmp_path, providers=_providers(tmp_path), default_provider="codex")
    reg = Registry(settings, start_reaper=False)
    try:
        with pytest.raises(RegistryError, match="container lane"):
            reg.create_agent("t", tmp_path)
        assert spawns.started == []
    finally:
        reg.shutdown()


def test_an_explicit_refused_provider_never_falls_back_to_glm(env):
    with pytest.raises(RegistryError):
        env.registry.create_agent("t", env.tmp, provider="codex", fallback="full")
    assert env.spawns.started == []
    assert not [r for r in _trace(env.tmp) if r.get("kind") == "run"], "a run record exists for a refused delegate"


def test_the_hop_loop_skips_a_refused_lane_visibly_and_runs_nothing(env):
    """glm is the primary and closed; the chain then reaches codex, which is refused. No other lane may take it."""
    until = datetime.now(UTC) + timedelta(hours=1)
    LaneState(env.settings.session_root).close("glm", until, "quota", "closed for the test")
    agent = env.registry.create_agent("t", env.tmp, provider="glm", fallback="full")
    agent.wait_ready(5)
    run = agent.delegate("do the thing", "true")
    assert run.done.wait(10), run.state
    assert run.state == FAILED, run.state
    assert env.spawns.started == []
    by_lane = {h["lane"]: h for h in run.hops}
    assert "codex" in by_lane, run.hops
    codex = by_lane["codex"]
    assert codex["outcome"] not in ("ran", "completed"), codex
    assert CONTAINER in (codex.get("message") or ""), codex
    assert run.lane != "codex"


# ---- MCP path ---------------------------------------------------------------------------------------------------------


@pytest.fixture
def mcp(env, monkeypatch):
    monkeypatch.setenv(config.CONFIG_ENV, str(env.tmp / "subagent.toml"))
    import importlib

    server = importlib.import_module("subagent.mcp_server")
    monkeypatch.setattr(server, "settings", env.settings)
    monkeypatch.setattr(server, "registry", env.registry)
    return server


@pytest.mark.parametrize("name", REFUSED)
@pytest.mark.parametrize("fallback", [None, "full"])
def test_mcp_delegate_is_rejected_before_any_child(mcp, env, name, fallback):
    result = anyio.run(partial(mcp.delegate, task="x", verification="true", provider=name, fallback=fallback))
    assert result["state"] == "rejected", result
    assert CONTAINER in result["error"] and name in result["error"], result
    assert result["provider"] == name
    assert env.spawns.started == []
    assert env.registry.agents() == []


def test_mcp_delegate_on_the_deprecated_lane_alias_is_rejected_too(mcp, env):
    result = anyio.run(partial(mcp.delegate, task="x", verification="true", lane="grok"))
    assert result["state"] == "rejected" and CONTAINER in result["error"], result
    assert env.spawns.started == []


def test_mcp_list_shows_codex_and_grok_unavailable_and_closed_with_the_reason(mcp, env):
    out = anyio.run(mcp.list_agents)
    by = {p["name"]: p for p in out["providers"]}
    for name in REFUSED:
        assert by[name]["available"] is False, by[name]
        assert by[name]["status"]["state"] == "closed", by[name]["status"]
        assert CONTAINER in (by[name]["status"]["reason"] or ""), by[name]["status"]
    assert by["glm"]["available"] is True
    assert by["glm"]["status"]["state"] != "closed"


# ---- lanes ------------------------------------------------------------------------------------------------------------


def test_snapshot_reports_codex_and_grok_closed_with_the_reason(env):
    store = LaneStatusStore(env.settings.session_root)
    snap = store.snapshot(env.settings)
    for name in REFUSED:
        assert snap[name]["state"] == "closed", snap[name]
        assert CONTAINER in (snap[name]["reason"] or "") and name in snap[name]["reason"]
    assert snap["glm"]["state"] != "closed" and CONTAINER not in (snap["glm"]["reason"] or "")


def test_snapshot_closes_a_lane_whatever_the_stored_record_says_and_does_not_write_it_back(env):
    store = LaneStatusStore(env.settings.session_root)
    store.record_probe("codex", True, detail=None)
    path = Path(env.settings.session_root) / FILENAME
    stored = json.loads(path.read_text())["codex"]
    assert store.snapshot(env.settings)["codex"]["state"] == "closed"
    assert json.loads(path.read_text())["codex"] == stored
    assert CONTAINER not in json.dumps(stored)


def test_the_lanes_command_prints_both_lanes_closed(env, monkeypatch, capsys):
    monkeypatch.setattr(cli, "_prompt_turn", lambda *a, **k: pytest.fail("lanes --json must not probe"))
    monkeypatch.setattr(config, "load", lambda **kw: env.settings)
    assert cli.main(["lanes", "--json"]) == 0
    out = json.loads(capsys.readouterr().out)
    for name in REFUSED:
        assert out[name]["state"] == "closed" and CONTAINER in (out[name]["reason"] or ""), out[name]
    assert out["glm"]["state"] != "closed"


def test_the_stale_lane_probe_does_not_prompt_codex_or_grok(env, monkeypatch):
    monkeypatch.setattr(lane_status.health, "_http_get",
                        lambda *a, **k: pytest.fail("a probe touched the network"))
    prompted: list[str] = []

    def prompt(settings, cfg, **kw):
        prompted.append(cfg.name)
        return {"ok": True, "output_tokens": 1, "ttft_seconds": 0.1, "wall_seconds": 0.1}

    probe_stale_lanes(env.settings, LaneStatusStore(env.settings.session_root), prompt)
    assert not set(prompted) & set(REFUSED), prompted


# ---- doctor -----------------------------------------------------------------------------------------------------------


class Probes:
    def __init__(self):
        self.health: list[str] = []
        self.prompts: list[str] = []

    def install(self, monkeypatch):
        def health(cfg):
            self.health.append(cfg.name)
            return SimpleNamespace(ok=True, message="ok")

        def prompt(settings, cfg):
            self.prompts.append(cfg.name)
            return {"ok": True, "output_tokens": 1, "ttft_seconds": 0.1, "wall_seconds": 0.1}

        monkeypatch.setattr(cli, "health_check", health)
        monkeypatch.setattr(cli, "_prompt_turn", prompt)


@pytest.fixture
def doctor_cfg(tmp_path, monkeypatch):
    text = (
        "[core]\n"
        'default_provider = "glm"\n'
        f'session_root = "{tmp_path / "sessions"}"\n\n'
        "[providers.glm]\n"
        'driver = "claude"\n'
        f'binary = "{_bin(tmp_path, "claude")}"\n'
        'base_url = "http://127.0.0.1:1"\n'
        'api_key = "k"\n\n'
        "[providers.codex]\n"
        'driver = "codex"\n'
        f'binary = "{_bin(tmp_path, "codex")}"\n\n'
        "[providers.grok]\n"
        'driver = "grok"\n'
        f'binary = "{_bin(tmp_path, "grok")}"\n'
    )
    path = tmp_path / "doctor.toml"
    path.write_text(text, encoding="utf-8")
    monkeypatch.setenv(config.CONFIG_ENV, str(path))


def _rows(capsys):
    return {r["name"]: r for r in json.loads(capsys.readouterr().out)["providers"]}


def test_doctor_json_rows_are_unavailable_with_the_reason_and_not_probed(doctor_cfg, darwin, monkeypatch, capsys):
    probes = Probes()
    probes.install(monkeypatch)
    assert cli.main(["doctor", "--json", "--prompt"]) == 0, "being refused is not itself a hard failure"
    rows = _rows(capsys)
    for name in REFUSED:
        row = rows[name]
        assert row.get("available") is False, row
        assert name in (row.get("reason") or "") and CONTAINER in row["reason"], row
        assert row.get("health") == "skipped: refused", row
        assert row.get("health_ok") is not True
        assert not row.get("prompt")
    assert probes.health == ["glm"], probes.health
    assert probes.prompts == ["glm"], probes.prompts
    assert rows["glm"].get("available") is not False and rows["glm"].get("health") == "ok"


def test_doctor_no_probe_still_marks_them_unavailable(doctor_cfg, darwin, monkeypatch, capsys):
    Probes().install(monkeypatch)
    assert cli.main(["doctor", "--no-probe", "--json"]) == 0
    rows = _rows(capsys)
    for name in REFUSED:
        assert rows[name].get("available") is False and CONTAINER in rows[name]["reason"]


def test_doctor_text_table_shows_the_marker_and_stderr_carries_the_reason(doctor_cfg, darwin, monkeypatch, capsys):
    Probes().install(monkeypatch)
    cli.main(["doctor"])
    out = capsys.readouterr()
    assert "skipped: refused" in out.out, out.out
    assert "codex: unavailable:" in out.err and CONTAINER in out.err, out.err
    assert "grok: unavailable:" in out.err


# ---- no silent fallback -----------------------------------------------------------------------------------------------


def test_refusal_is_an_error_not_a_reroute_in_every_fallback_mode(env):
    for mode in ("none", "local", "full"):
        with pytest.raises(RegistryError):
            env.registry.create_agent("t", env.tmp, provider="grok", fallback=mode)
    assert env.spawns.started == []
    assert env.registry.agents() == []
    assert not [r for r in _trace(env.tmp) if r.get("kind") in ("run", "hop")]
