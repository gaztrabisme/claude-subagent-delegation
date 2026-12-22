"""v2.1 lane roles: config, profile blocks, role routing, lanes view, delegate and trace.

SPEC.md in this folder is the contract. Offline: no CLI runs, Agent.delegate is stubbed.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

import pytest

from subagent import cli, config, mcp_server
from subagent.config import ConfigError
from subagent.runs import COMPLETED, Agent, Registry, Run
from subagent.telemetry.trace import SCHEMA, Trace
from tests.conftest import make_settings, write_config

BLOCK = "Review the diff only.\nReport each finding with file:line and evidence."
PROFILE_TEXT = (
    "# gemini lane profile\n\nOrchestrator notes, never sent.\n\n"
    f"## Worker brief\n\n{BLOCK}\n\n## Known failures\n\nnot sent either\n"
)


def _glm(**patch: Any) -> dict[str, Any]:
    table: dict[str, Any] = {
        "driver": "claude",
        "base_url": "https://api.z.ai/api/anthropic",
        "model": "glm-test",
        "api_key_env": "GLM_API_KEY",
        "vendor": "zai",
    }
    table.update(patch)
    return table


def _providers(profile: Path | None = None) -> dict[str, Any]:
    gemini = _glm(isolation="container", roles=["reviewer"], family="google")
    if profile is not None:
        gemini["profile"] = str(profile)
    return {
        "glm": _glm(),
        "omlx": _glm(isolation="container", roles=["builder", "reviewer"], family="qwen"),
        "gemini": gemini,
        "deepseek": _glm(isolation="container", roles=["builder", "reviewer"],
                         family="deepseek"),
        "codex": _glm(isolation="host", roles=["reviewer"], family="openai"),
    }


def _settings(tmp_path: Path, routing: dict[str, list[str]] | None = None,
              profile: Path | None = None, providers: dict[str, Any] | None = None):
    """make_settings plus an optional [routing] table, loaded back through config."""
    settings = make_settings(tmp_path, providers or _providers(profile))
    if routing is None:
        return settings
    # Re-write the same file with a [routing] table appended, then load again.
    path = tmp_path / "subagent.toml"
    text = path.read_text()
    lines = ["[routing]"] + [
        f"{role} = {json.dumps(order)}" for role, order in routing.items()
    ]
    path.write_text(text + "\n" + "\n".join(lines) + "\n")
    loaded = config.load(extra=path)
    loaded.session_root.mkdir(parents=True, exist_ok=True)
    return loaded


def _snap(states: dict[str, str] | None = None, free: dict[str, int] | None = None,
          names=("glm", "omlx", "gemini", "deepseek", "codex")) -> dict[str, Any]:
    states = states or {}
    free = free or {}
    return {
        name: {"state": states.get(name, "open"), "reason": None,
               "slots": {"limit": 1, "live": 0, "free": free.get(name, 1)}}
        for name in names
    }


REVIEW_ORDER = {"reviewer": ["gemini", "deepseek", "omlx", "codex"]}


# --- config -----------------------------------------------------------------


def test_config_roles_family_profile_are_parsed(tmp_path: Path) -> None:
    profile = tmp_path / "gemini.md"
    profile.write_text(PROFILE_TEXT)
    settings = _settings(tmp_path, profile=profile)
    gemini = settings.providers["gemini"]
    assert tuple(gemini.extra["roles"]) == ("reviewer",)
    assert gemini.extra["family"] == "google"
    assert gemini.extra["profile"] == str(profile)
    assert tuple(settings.providers["omlx"].extra["roles"]) == ("builder", "reviewer")


def test_config_without_roles_is_unchanged(tmp_path: Path) -> None:
    settings = make_settings(tmp_path)
    for cfg in settings.providers.values():
        assert "roles" not in cfg.extra
        assert "family" not in cfg.extra
        assert "profile" not in cfg.extra
    assert settings.routing == {}


def test_config_profile_tilde_is_expanded(tmp_path: Path) -> None:
    providers = _providers()
    providers["gemini"]["profile"] = "~/lane-profiles/gemini.md"
    settings = _settings(tmp_path, providers=providers)
    value = settings.providers["gemini"].extra["profile"]
    assert value == str(Path("~/lane-profiles/gemini.md").expanduser())


@pytest.mark.parametrize("patch", [
    {"roles": "reviewer"},
    {"roles": ["Reviewer"]},
    {"roles": [""]},
    {"roles": [1]},
    {"family": ["qwen"]},
    {"family": "Qwen Family"},
    {"profile": "relative/gemini.md"},
    {"profile": ""},
])
def test_config_bad_role_values_are_refused(tmp_path: Path, patch: dict[str, Any]) -> None:
    providers = _providers()
    providers["gemini"].update(patch)
    with pytest.raises(ConfigError, match="gemini"):
        make_settings(tmp_path, providers)


def test_config_routing_order_is_read(tmp_path: Path) -> None:
    settings = _settings(tmp_path, routing=REVIEW_ORDER)
    assert tuple(settings.routing["reviewer"]) == ("gemini", "deepseek", "omlx", "codex")


@pytest.mark.parametrize("order", [["nope"], ["glm"]])
def test_config_routing_names_must_declare_the_role(tmp_path: Path, order) -> None:
    with pytest.raises(ConfigError):
        _settings(tmp_path, routing={"reviewer": order})


# --- profile block ------------------------------------------------------------


def test_profile_block_is_the_worker_brief_section(tmp_path: Path) -> None:
    from subagent.roles import profile_block

    path = tmp_path / "p.md"
    path.write_text(PROFILE_TEXT)
    block = profile_block(path)
    assert block == BLOCK
    assert "never sent" not in block and "not sent either" not in block


def test_profile_block_heading_is_case_insensitive(tmp_path: Path) -> None:
    from subagent.roles import profile_block

    path = tmp_path / "p.md"
    path.write_text("## WORKER BRIEF\n\nshort block\n")
    assert profile_block(path) == "short block"


@pytest.mark.parametrize("text", [
    "# profile\n\n## Use for\n\nno worker section\n",
    "## Worker brief\n\n\n## Next\n\nempty section above\n",
])
def test_profile_block_missing_or_empty_section_is_refused(tmp_path: Path, text: str) -> None:
    from subagent.roles import ProfileError, profile_block

    path = tmp_path / "p.md"
    path.write_text(text)
    with pytest.raises(ProfileError, match="p.md"):
        profile_block(path)


def test_profile_block_missing_file_is_refused(tmp_path: Path) -> None:
    from subagent.roles import ProfileError, profile_block

    with pytest.raises(ProfileError, match="absent.md"):
        profile_block(tmp_path / "absent.md")


def test_profile_block_over_cap_is_refused(tmp_path: Path) -> None:
    from subagent.roles import PROFILE_BLOCK_MAX_CHARS, ProfileError, profile_block

    assert 0 < PROFILE_BLOCK_MAX_CHARS <= 2000
    path = tmp_path / "p.md"
    path.write_text("## Worker brief\n\n" + "x" * (PROFILE_BLOCK_MAX_CHARS + 1) + "\n")
    with pytest.raises(ProfileError, match=str(PROFILE_BLOCK_MAX_CHARS)):
        profile_block(path)


def test_prefix_brief_puts_block_before_prompt() -> None:
    from subagent.roles import prefix_brief

    text = prefix_brief("gemini", BLOCK, "Do the task.")
    assert text.index(BLOCK) < text.index("Do the task.")
    assert "gemini" in text.split(BLOCK)[0]
    assert text.endswith("Do the task.")


# --- routing table (pure) ------------------------------------------------------


def _pick(settings, snapshot, role="reviewer", exclude=None, check=None):
    from subagent.roles import pick_lane

    return pick_lane(settings, snapshot, role, exclude_family=exclude, check=check)


def test_route_reviewer_of_qwen_build_goes_to_gemini_when_open(tmp_path: Path) -> None:
    settings = _settings(tmp_path, routing=REVIEW_ORDER)
    pick = _pick(settings, _snap(), exclude="qwen")
    assert pick.provider == "gemini"
    assert pick.family == "google"
    assert pick.role == "reviewer"
    assert pick.exclude_family == "qwen"
    assert "gemini" in pick.reason
    assert pick.skipped == []
    assert set(pick.as_dict()) >= {"role", "provider", "family", "exclude_family", "reason",
                                   "skipped", "order"}


def test_route_gemini_closed_goes_to_next_non_qwen_lane(tmp_path: Path) -> None:
    settings = _settings(tmp_path, routing=REVIEW_ORDER)
    pick = _pick(settings, _snap(states={"gemini": "closed"}), exclude="qwen")
    assert pick.provider == "deepseek"
    assert [s["provider"] for s in pick.skipped] == ["gemini"]
    assert "closed" in pick.skipped[0]["reason"]


def test_route_never_picks_excluded_family(tmp_path: Path) -> None:
    settings = _settings(tmp_path, routing=REVIEW_ORDER)
    from subagent.roles import RouteError

    # omlx (qwen) is excluded and codex is uncontained: nothing left, so a refusal, never None.
    with pytest.raises(RouteError) as info:
        _pick(settings, _snap(states={"gemini": "closed", "deepseek": "closed"}),
              exclude="qwen")
    reasons = {s["provider"]: s["reason"] for s in info.value.skipped}
    assert "excluded" in reasons["omlx"] and "uncontained" in reasons["codex"]


def test_route_lane_without_slot_count_is_not_picked(tmp_path: Path) -> None:
    settings = _settings(tmp_path, routing=REVIEW_ORDER)
    snapshot = _snap()
    snapshot["gemini"] = {"state": "open", "reason": None}  # no slots reading
    pick = _pick(settings, snapshot)
    assert pick.provider == "deepseek"
    assert pick.skipped[0]["provider"] == "gemini"


def test_route_refuses_when_no_open_contained_lane(tmp_path: Path) -> None:
    from subagent.roles import RouteError

    settings = _settings(tmp_path, routing=REVIEW_ORDER)
    snapshot = _snap(states={"gemini": "closed"}, free={"deepseek": 0})
    with pytest.raises(RouteError) as info:
        _pick(settings, snapshot, exclude="qwen")
    message = str(info.value)
    assert "no open contained lane for role" in message
    assert "gemini" in message and "closed" in message
    assert "deepseek" in message and "no free slot" in message
    assert "omlx" in message and "excluded" in message
    assert "codex" in message and "uncontained" in message
    reasons = {s["provider"]: s["reason"] for s in info.value.skipped}
    assert set(reasons) == {"gemini", "deepseek", "omlx", "codex"}


def test_route_unknown_state_is_not_open(tmp_path: Path) -> None:
    settings = _settings(tmp_path, routing=REVIEW_ORDER)
    pick = _pick(settings, _snap(states={"gemini": "unknown"}))
    assert pick.provider == "deepseek"
    assert "unknown" in pick.skipped[0]["reason"]


def test_route_check_refusal_skips_lane(tmp_path: Path) -> None:
    settings = _settings(tmp_path, routing=REVIEW_ORDER)
    pick = _pick(settings, _snap(),
                 check=lambda cfg: "not available here" if cfg.name == "gemini" else None)
    assert pick.provider == "deepseek"
    assert pick.skipped == [{"provider": "gemini", "reason": "not available here"}]


def test_route_exclude_other_family(tmp_path: Path) -> None:
    settings = _settings(tmp_path, routing=REVIEW_ORDER)
    pick = _pick(settings, _snap(), exclude="google")
    assert pick.provider == "deepseek"


def test_route_without_routing_table_uses_config_order(tmp_path: Path) -> None:
    from subagent.roles import role_order

    settings = _settings(tmp_path)
    assert role_order(settings, "reviewer") == ["omlx", "gemini", "deepseek", "codex"]
    assert role_order(settings, "builder") == ["omlx", "deepseek"]
    assert _pick(settings, _snap()).provider == "omlx"
    assert _pick(settings, _snap(), exclude="qwen").provider == "gemini"


def test_route_partial_routing_table_appends_the_rest(tmp_path: Path) -> None:
    from subagent.roles import role_order

    settings = _settings(tmp_path, routing={"reviewer": ["deepseek"]})
    assert role_order(settings, "reviewer") == ["deepseek", "omlx", "gemini", "codex"]


def test_route_role_nobody_declares_is_refused(tmp_path: Path) -> None:
    from subagent.roles import RouteError

    settings = _settings(tmp_path)
    with pytest.raises(RouteError, match="no lane declares role"):
        _pick(settings, _snap(), role="security-attacker")


def test_check_explicit(tmp_path: Path) -> None:
    from subagent.roles import check_explicit

    settings = _settings(tmp_path)
    p = settings.providers
    assert check_explicit(p["gemini"], "reviewer", "qwen") is None
    assert check_explicit(p["omlx"], "reviewer", "qwen")
    assert check_explicit(p["gemini"], "builder", None)
    assert check_explicit(p["glm"], "reviewer", None)
    assert check_explicit(p["glm"], None, "qwen") is None


def test_role_coverage(tmp_path: Path) -> None:
    from subagent.roles import role_coverage

    settings = _settings(tmp_path, routing=REVIEW_ORDER)
    cover = role_coverage(settings, _snap(states={"omlx": "closed", "deepseek": "closed"}))
    assert cover["roles"]["reviewer"]["open"] == ["gemini"]
    assert set(cover["roles"]["reviewer"]["lanes"]) == {"gemini", "deepseek", "omlx", "codex"}
    assert cover["roles"]["builder"]["open"] == []
    assert cover["uncovered"] == ["builder"]


# --- lanes --json ------------------------------------------------------------------


def _cli_config(tmp_path: Path, monkeypatch, providers: dict[str, Any]) -> Path:
    session_root = tmp_path / "sessions"
    session_root.mkdir()
    path = write_config(tmp_path / "cli.toml", {
        "core": {"workspace": str(tmp_path), "session_root": str(session_root),
                 "default_provider": "glm", "trace": "off"},
        "providers": providers,
    })
    monkeypatch.setenv(config.CONFIG_ENV, str(path))
    return session_root


def test_lanes_json_shows_roles_family_and_coverage(tmp_path: Path, monkeypatch, capsys) -> None:
    from subagent.lane_status import LaneStatusStore

    session_root = _cli_config(tmp_path, monkeypatch, _providers())
    store = LaneStatusStore(session_root)
    store.record_probe("gemini", True)
    monkeypatch.setattr(cli, "_prompt_turn", lambda *a, **k: pytest.fail("no probe"))
    assert cli.main(["lanes", "--json"]) == 0
    data = json.loads(capsys.readouterr().out)
    assert data["gemini"]["roles"] == ["reviewer"]
    assert data["gemini"]["family"] == "google"
    assert data["gemini"]["contained"] is True
    assert data["codex"]["contained"] is False
    assert data["glm"]["roles"] == []
    assert data["glm"]["family"] is None
    cover = data["role_coverage"]
    assert cover["roles"]["reviewer"]["open"] == ["gemini"]
    assert cover["uncovered"] == ["builder"]


def test_lanes_json_without_roles_keeps_top_level_keys(tmp_path: Path, monkeypatch,
                                                      capsys) -> None:
    _cli_config(tmp_path, monkeypatch, {"glm": _glm()})
    assert cli.main(["lanes", "--json"]) == 0
    data = json.loads(capsys.readouterr().out)
    assert set(data) == {"glm"}


# --- delegate ------------------------------------------------------------------------


class _Run:
    run_id, agent_id, state, lane, fallback = "r", "a", "completed", None, "none"

    def detail(self):
        return {"run_id": "r", "agent_id": "a", "state": "completed"}

    def summary(self):
        return self.detail()


@pytest.fixture()
def served(tmp_path: Path, monkeypatch):
    profile = tmp_path / "gemini.md"
    profile.write_text(PROFILE_TEXT)
    ws = tmp_path / "ws"
    ws.mkdir()
    settings = _settings(tmp_path, routing=REVIEW_ORDER, profile=profile)
    registry = Registry(settings, start_reaper=False)
    seen: dict[str, Any] = {"calls": 0}

    def fake_delegate(self, prompt, *args, **kwargs):
        seen["calls"] += 1
        seen["prompt"] = prompt
        seen["provider"] = self.cfg.name
        seen["fallback"] = self.fallback
        seen["lane_pick"] = getattr(self, "lane_pick", None)
        run = _Run()
        run.lane = self.cfg.name
        return run

    monkeypatch.setattr(Agent, "delegate", fake_delegate)
    monkeypatch.setattr(Agent, "wait_ready", lambda self, timeout=None: None)
    monkeypatch.setattr(mcp_server, "_result", lambda run: run.detail())
    monkeypatch.setattr(mcp_server, "settings", settings)
    monkeypatch.setattr(mcp_server, "registry", registry)
    return registry, ws, seen


def _open(registry: Registry, *names: str) -> None:
    for name in names:
        registry.lane_status.record_probe(name, True)


def _delegate(ws: Path, **kwargs):
    return asyncio.run(mcp_server.delegate("Do the task.", "true", workspace=str(ws), **kwargs))


def test_delegate_role_routes_to_gemini_with_profile_block(served) -> None:
    registry, ws, seen = served
    _open(registry, "omlx", "gemini", "deepseek", "codex")
    out = _delegate(ws, role="reviewer", exclude_family="qwen")
    assert out.get("state") != "rejected", out
    assert seen["provider"] == "gemini"
    assert out["lane"] == "gemini"
    assert out["lane_pick"]["provider"] == "gemini"
    assert out["lane_pick"]["role"] == "reviewer"
    assert out["lane_pick"]["exclude_family"] == "qwen"
    assert seen["lane_pick"]["provider"] == "gemini"
    assert seen["prompt"].index(BLOCK) < seen["prompt"].index("Do the task.")
    assert "never sent" not in seen["prompt"]
    assert seen["fallback"] == "none"


def test_delegate_role_falls_to_deepseek_without_profile(served) -> None:
    registry, ws, seen = served
    _open(registry, "omlx", "deepseek", "codex")  # gemini stays unknown
    out = _delegate(ws, role="reviewer", exclude_family="qwen")
    assert seen["provider"] == "deepseek"
    assert out["lane_pick"]["skipped"][0]["provider"] == "gemini"
    assert seen["prompt"] == "Do the task."


def test_delegate_role_with_no_open_lane_is_rejected(served) -> None:
    registry, ws, seen = served
    _open(registry, "omlx", "codex")  # qwen excluded, codex uncontained
    out = _delegate(ws, role="reviewer", exclude_family="qwen")
    assert out["state"] == "rejected"
    assert "no open contained lane for role" in out["error"]
    assert out["role"] == "reviewer"
    assert seen["calls"] == 0
    assert registry.agents() == []


def test_delegate_explicit_provider_of_excluded_family_is_rejected(served) -> None:
    registry, ws, seen = served
    _open(registry, "omlx")
    out = _delegate(ws, provider="omlx", role="reviewer", exclude_family="qwen")
    assert out["state"] == "rejected"
    assert seen["calls"] == 0


def test_delegate_explicit_provider_without_role_is_rejected(served) -> None:
    _registry, ws, seen = served
    out = _delegate(ws, provider="glm", role="reviewer")
    assert out["state"] == "rejected"
    assert seen["calls"] == 0


def test_delegate_role_with_fallback_is_rejected(served) -> None:
    registry, ws, seen = served
    _open(registry, "gemini")
    out = _delegate(ws, role="reviewer", fallback="full")
    assert out["state"] == "rejected"
    assert seen["calls"] == 0


def test_delegate_exclude_family_alone_is_rejected(served) -> None:
    _registry, ws, seen = served
    out = _delegate(ws, exclude_family="qwen")
    assert out["state"] == "rejected"
    assert seen["calls"] == 0


def test_delegate_explicit_provider_gets_its_profile(served) -> None:
    registry, ws, seen = served
    out = _delegate(ws, provider="gemini")
    assert out.get("state") != "rejected", out
    assert BLOCK in seen["prompt"]
    assert "lane_pick" not in out


def test_delegate_without_role_is_unchanged(served) -> None:
    _registry, ws, seen = served
    out = _delegate(ws, provider="glm")
    assert seen["prompt"] == "Do the task."
    assert seen["lane_pick"] is None
    assert "lane_pick" not in out


def test_delegate_unreadable_profile_is_rejected(served, tmp_path: Path) -> None:
    registry, ws, seen = served
    (tmp_path / "gemini.md").write_text("# no worker brief here\n")
    _open(registry, "gemini")
    out = _delegate(ws, role="reviewer")
    assert out["state"] == "rejected"
    assert "gemini.md" in out["error"]
    assert seen["calls"] == 0


# --- trace and run -------------------------------------------------------------------


def test_create_agent_keeps_lane_pick(tmp_path: Path) -> None:
    settings = _settings(tmp_path)
    registry = Registry(settings, start_reaper=False)
    pick = {"role": "reviewer", "provider": "glm", "family": None, "exclude_family": None,
            "reason": "test", "skipped": [], "order": []}
    agent = registry.create_agent("a", tmp_path, provider="glm", lane_pick=pick)
    try:
        assert agent.lane_pick == pick
    finally:
        agent.close("test done")


def test_run_has_lane_pick_field_default_none() -> None:
    run = Run(run_id="r1", agent_id="a1", prompt="t")
    assert run.lane_pick is None
    assert run.route is False


def test_trace_run_record_carries_lane_pick(tmp_path: Path) -> None:
    from tests.test_trace_schema import problems

    run = Run(run_id="r1", agent_id="a1", prompt="task", state=COMPLETED)
    run.started_at, run.finished_at = 1, 2
    run.lane_pick = {"role": "reviewer", "provider": "gemini", "family": "google",
                     "exclude_family": "qwen", "reason": "first open", "skipped": [],
                     "order": ["gemini"]}
    path = tmp_path / "trace.jsonl"
    Trace(path).run(run, str(tmp_path), "m")
    record = json.loads(path.read_text())
    assert record["schema"] == SCHEMA == 3
    assert record["lane_pick"]["provider"] == "gemini"
    assert problems(record) == []


def test_trace_run_record_without_lane_pick_has_no_field(tmp_path: Path) -> None:
    run = Run(run_id="r2", agent_id="a2", prompt="task", state=COMPLETED)
    run.started_at, run.finished_at = 1, 2
    path = tmp_path / "trace.jsonl"
    Trace(path).run(run, str(tmp_path), "m")
    assert "lane_pick" not in json.loads(path.read_text())


def test_no_machine_values_in_roles_module() -> None:
    src = (Path(__file__).resolve().parents[2] / "src" / "subagent" / "roles.py").read_text()
    for needle in ("198.51.100", "192.0.2", "/Users/", ".omlx/settings", "workflow-config"):
        assert needle not in src


def test_delegate_explicit_provider_with_exclude_family_never_falls_back(served) -> None:
    """Review finding (DeepSeek, HIGH): exclude_family must also switch the fallback chain off,
    or a refused primary could move the run to a lane of the excluded family."""
    _registry, ws, seen = served
    out = _delegate(ws, provider="gemini", exclude_family="qwen")
    assert out.get("state") != "rejected", out
    assert seen["fallback"] == "none"


@pytest.mark.parametrize("mode", ["full", "local"])
def test_delegate_explicit_provider_exclude_family_with_fallback_is_rejected(served, mode) -> None:
    _registry, ws, seen = served
    out = _delegate(ws, provider="gemini", exclude_family="qwen", fallback=mode)
    assert out["state"] == "rejected"
    assert seen["calls"] == 0


def test_delegate_explicit_provider_with_role_never_falls_back(served) -> None:
    _registry, ws, seen = served
    out = _delegate(ws, provider="gemini", role="reviewer")
    assert out.get("state") != "rejected", out
    assert seen["fallback"] == "none"
