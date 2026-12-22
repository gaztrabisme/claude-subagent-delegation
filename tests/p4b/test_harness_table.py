"""`container_driver.harness_for(cfg)`: one Harness record per container driver (SPEC section 3)."""

from __future__ import annotations

import dataclasses

import pytest

from tests.conftest import make_settings

from .conftest import LANE, NODE_TAG, agy_provider, container_provider, dsh_provider

FIELDS = ("argv", "env", "route", "env_role", "parse_events", "image",
          "needs_key", "proxy", "mounts")  # v2.1 login lanes add the last three


def _cfg(tmp_path, table, name=LANE):
    settings = make_settings(tmp_path, providers={name: table})
    return settings, settings.provider(name)


def test_harness_has_exactly_the_six_fields():
    from subagent.container_driver import Harness

    assert dataclasses.is_dataclass(Harness)
    assert tuple(f.name for f in dataclasses.fields(Harness)) == FIELDS


def test_container_drivers_are_exactly_claude_antigravity_and_dsh():
    from subagent.container_driver import CONTAINER_DRIVERS

    assert set(CONTAINER_DRIVERS) == {"claude", "antigravity", "dsh", "codex"}  # v2.1


def test_the_claude_entry_is_the_p3_driver_unchanged(tmp_path):
    from subagent import container_driver as cd

    _, cfg = _cfg(tmp_path, container_provider())
    harness = cd.harness_for(cfg)
    assert isinstance(harness, cd.Harness)
    assert harness.argv is cd.worker_argv
    assert harness.env is cd.worker_env
    assert harness.route is cd.worker_route
    assert harness.parse_events is cd.parse_events
    assert harness.image is cd.worker_image_tag
    assert harness.env_role == "anthropic"


def test_the_claude_entry_follows_a_patched_module_function(tmp_path, monkeypatch):
    """A patch of `container_driver.worker_route` (as tests/p3_bind_r7 does) reaches the harness."""
    from subagent import container_driver as cd

    def worker_route(cfg):
        raise RuntimeError("patched")

    monkeypatch.setattr("subagent.container_driver.worker_route", worker_route)
    _, cfg = _cfg(tmp_path, container_provider())
    assert cd.harness_for(cfg).route is worker_route


def test_the_claude_entry_produces_the_p3_argv_env_and_route(tmp_path, monkeypatch):
    from subagent import container_driver as cd

    monkeypatch.setenv("P3_UPSTREAM_KEY", "upstream-secret-9f8e7d6c5b4a")
    settings, cfg = _cfg(tmp_path, container_provider())
    harness = cd.harness_for(cfg)
    assert harness.argv(cfg, settings, "do it", "m1", resume=None, max_steps=7) == [
        "claude", "-p", "do it", "--output-format", "stream-json", "--verbose",
        "--model", "m1", "--max-turns", "7", "--dangerously-skip-permissions",
        "--strict-mcp-config", "--setting-sources", "",
    ]
    assert harness.env(cfg, settings) == {
        "PATH": "/usr/local/bin:/usr/bin:/bin",
        "HOME": "/home/worker",
        "LANG": "C.UTF-8",
        "TERM": "dumb",
    }
    route = harness.route(cfg)
    assert route.upstream_base == cfg.base_url
    assert route.inject_headers == {"Authorization": "Bearer upstream-secret-9f8e7d6c5b4a"}
    assert [(m, p, set(k)) for m, p, k in route.allow] == [
        (m, p, set(k)) for m, p, k in cd.CLAUDE_PATHS
    ]


def test_the_claude_image_is_the_vm_image_unless_worker_image_is_set(tmp_path):
    from subagent import container_driver as cd

    (tmp_path / "a").mkdir()
    settings, cfg = _cfg(tmp_path / "a", container_provider())
    assert cd.harness_for(cfg).image(cfg, settings.vm) == settings.vm.image_tag
    (tmp_path / "b").mkdir()
    settings, cfg = _cfg(tmp_path / "b", container_provider(worker_image=NODE_TAG))
    assert cd.harness_for(cfg).image(cfg, settings.vm) == NODE_TAG
    assert cd.worker_image_tag(cfg, settings.vm) == NODE_TAG


@pytest.mark.parametrize("table, role", [
    (agy_provider, "gemini"),
    (dsh_provider, "deepseek"),
])
def test_the_reviewer_entries_exist_and_select_their_role(tmp_path, table, role):
    from subagent import container_driver as cd
    from subagent.vm import ENV_ROLES

    _, cfg = _cfg(tmp_path, table(), name="rev")
    harness = cd.harness_for(cfg)
    assert isinstance(harness, cd.Harness)
    assert harness.env_role == role
    assert role in ENV_ROLES
    for name in ("argv", "env", "route", "parse_events", "image"):
        assert callable(getattr(harness, name)), name


def test_the_entry_follows_the_driver_not_the_lane_name(tmp_path):
    from subagent import container_driver as cd

    _, cfg = _cfg(tmp_path, agy_provider(), name="claude")
    assert cd.harness_for(cfg).env_role == "gemini"


def test_a_driver_without_a_container_harness_is_refused(tmp_path):
    from subagent import container_driver as cd

    _, cfg = _cfg(tmp_path, {"driver": "codex", "binary": "/nonexistent/x"}, name="cx")
    with pytest.raises(ValueError, match="codex"):
        cd.harness_for(cfg)
