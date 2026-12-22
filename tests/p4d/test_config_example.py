"""Config rules for a contained dsh lane, examples/config.dsh.toml, and the no-host-value rule on
the P4d sources (SPEC sections 9 and 10)."""

from __future__ import annotations

import re
import tomllib

import pytest

from subagent.config import ConfigError
from tests.conftest import make_settings

from .conftest import DSH_TAG, IMAGES, KEY_ENV, REPO, dsh_table

EXAMPLE = REPO / "examples" / "config.dsh.toml"
DRIVER = REPO / "src" / "subagent" / "container_driver.py"
HOST_VALUES = re.compile(r"100\.106\.|192\.168\.|Tailscale|\.omlx|/Users/|/home/(?!worker\b)")
KEY_SHAPES = re.compile(r"sk-[A-Za-z0-9]{10,}")


# --- config ----------------------------------------------------------------------------


@pytest.mark.parametrize("model", [None, "", "   "], ids=["absent", "empty", "blank"])
def test_a_contained_dsh_lane_without_a_model_is_a_config_error(tmp_path, model):
    with pytest.raises(ConfigError, match="model"):
        make_settings(tmp_path, providers={"ds": dsh_table(model=model)})


def test_a_host_dsh_lane_without_a_model_still_loads(tmp_path):
    settings = make_settings(tmp_path, providers={
        "ds": dsh_table(model=None, isolation="host")})
    assert settings.provider("ds").driver == "dsh"


def test_a_contained_dsh_lane_in_login_mode_is_a_config_error(tmp_path):
    """C10 / RR-01: a contained DeepSeek lane holds no account login; only the bridge key."""
    with pytest.raises(ConfigError, match="login"):
        make_settings(tmp_path, providers={"ds": dsh_table(auth="login", api_key_env=None)})


def test_a_host_dsh_lane_in_login_mode_still_loads(tmp_path):
    settings = make_settings(tmp_path, providers={
        "ds": dsh_table(auth="login", api_key_env=None, isolation="host")})
    assert settings.provider("ds").extra.get("auth") == "login"


# --- the example -----------------------------------------------------------------------


def _example() -> tuple[str, dict]:
    text = EXAMPLE.read_text(encoding="utf-8")
    return text, tomllib.loads(text)


def _contained(data: dict) -> list[tuple[str, dict]]:
    return [(name, table) for name, table in (data.get("providers") or {}).items()
            if table.get("driver") == "dsh" and table.get("isolation") == "container"]


def test_the_example_shows_a_contained_dsh_lane_marked_experimental():
    _, data = _example()
    lanes = _contained(data)
    assert lanes, "no dsh provider with isolation = \"container\""
    for name, table in lanes:
        assert table.get("experimental") is True, name
        assert re.fullmatch(r"deepseek-[a-z0-9][a-z0-9.-]*", table.get("model", "")), name
        assert table.get("base_url") == "https://api.deepseek.com/anthropic", name
        assert re.fullmatch(r"[A-Z][A-Z0-9_]*", table.get("api_key_env", "")), name
        assert "api_key" not in table, "a key value never goes in a file (AGENTS rule 1)"
        assert "auth" not in table, name
        assert table.get("worker_image", DSH_TAG) == DSH_TAG


def test_the_example_keeps_its_host_lanes():
    _, data = _example()
    host = [t for t in data["providers"].values()
            if t.get("driver") == "dsh" and t.get("isolation", "host") == "host"]
    assert any(t.get("auth") == "login" for t in host)
    assert any(t.get("auth") is None for t in host)


def test_the_example_says_how_to_build_the_image_and_that_it_is_experimental():
    text, _ = _example()
    comments = "\n".join(line for line in text.splitlines() if line.lstrip().startswith("#"))
    assert re.search(r"(?i)experimental", comments)
    assert "--only dsh" in comments


def test_the_example_holds_no_key_or_host_value():
    text, _ = _example()
    assert not HOST_VALUES.search(text), HOST_VALUES.search(text)
    assert not KEY_SHAPES.search(text)


def test_the_example_lane_loads_and_builds_its_harness(tmp_path, monkeypatch):
    from subagent import container_driver as cd

    _, data = _example()
    name, table = _contained(data)[0]
    monkeypatch.setenv(table["api_key_env"], "FAKE-example-key")
    settings = make_settings(tmp_path, providers={name: dict(table)})
    cfg = settings.provider(name)
    harness = cd.harness_for(cfg)
    assert harness.argv(cfg, settings, "x", cfg.model) == ["subagent-dsh", table["model"], "x"]
    route = harness.route(cfg)
    assert route.name == "deepseek"
    assert route.inject_headers == {"x-api-key": "FAKE-example-key"}
    assert harness.image(cfg, settings.vm) == DSH_TAG
    assert harness.env_role == "deepseek"


# --- source hygiene --------------------------------------------------------------------


@pytest.mark.parametrize("path", [
    DRIVER, IMAGES / "Containerfile.dsh", IMAGES / "subagent-dsh", IMAGES / "pins.toml",
], ids=lambda p: p.name)
def test_no_host_path_address_or_key_in_the_p4d_sources(path):
    body = path.read_text(encoding="utf-8")
    assert not HOST_VALUES.search(body), (path.name, HOST_VALUES.search(body))
    assert not KEY_SHAPES.search(body)
    assert KEY_ENV not in body
