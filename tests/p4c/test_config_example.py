"""Config rules for a contained agy lane, examples/config.antigravity.toml, and the
no-host-value rule on the P4c sources (SPEC sections 8 and 9)."""

from __future__ import annotations

import re
import tomllib

import pytest

from subagent.config import ConfigError
from tests.conftest import make_settings

from .conftest import AGY_TAG, GEMINI_BASE, IMAGES, KEY_ENV, REPO, agy_table

EXAMPLE = REPO / "examples" / "config.antigravity.toml"
DRIVER = REPO / "src" / "subagent" / "container_driver.py"
HOST_VALUES = re.compile(r"100\.106\.|192\.168\.|Tailscale|\.omlx|AIza|/Users/|/home/(?!worker\b)")


# --- config ----------------------------------------------------------------------------


@pytest.mark.parametrize("model", [None, ""], ids=["absent", "empty"])
def test_a_contained_agy_lane_without_a_model_is_a_config_error(tmp_path, model):
    with pytest.raises(ConfigError, match="model"):
        make_settings(tmp_path, providers={"gem": agy_table(model=model)})


def test_a_host_agy_lane_without_a_model_still_loads(tmp_path):
    settings = make_settings(tmp_path, providers={
        "gem": agy_table(model=None, isolation="host", base_url=None, api_key_env=None)})
    assert settings.provider("gem").driver == "antigravity"


# --- the example -----------------------------------------------------------------------


def _example() -> tuple[str, dict]:
    text = EXAMPLE.read_text(encoding="utf-8")
    return text, tomllib.loads(text)


def _contained(data: dict) -> list[tuple[str, dict]]:
    return [(name, table) for name, table in (data.get("providers") or {}).items()
            if table.get("driver") == "antigravity" and table.get("isolation") == "container"]


def test_the_example_shows_a_contained_flash_lane_marked_experimental():
    _, data = _example()
    lanes = _contained(data)
    assert lanes, "no antigravity provider with isolation = \"container\""
    for name, table in lanes:
        assert table.get("experimental") is True, name
        assert re.fullmatch(r"Gemini [0-9.]+ Flash(?: \([A-Za-z]+\))?", table.get("model", "")), \
            table.get("model")
        assert table.get("base_url") == GEMINI_BASE
        assert re.fullmatch(r"[A-Z][A-Z0-9_]*", table.get("api_key_env", "")), name
        assert "api_key" not in table, "a key value never goes in a file (AGENTS rule 1)"
        assert table.get("worker_image", AGY_TAG) == AGY_TAG


def test_the_example_says_the_contained_path_is_not_mature():
    text, _ = _example()
    comments = "\n".join(line for line in text.splitlines() if line.lstrip().startswith("#"))
    assert re.search(r"(?i)experimental", comments)
    assert re.search(r"(?i)matur", comments), "S276: say this path is not fully matured"
    assert re.search(r"(?i)flash", comments) or re.search(r"(?i)free[- ]tier", comments)


def test_the_example_holds_no_key_or_host_value():
    text, _ = _example()
    assert not HOST_VALUES.search(text), HOST_VALUES.search(text)


def test_the_example_lane_loads_and_builds_its_harness(tmp_path, monkeypatch):
    from subagent import container_driver as cd

    _, data = _example()
    name, table = _contained(data)[0]
    monkeypatch.setenv(table["api_key_env"], "FAKE-example-key")
    settings = make_settings(tmp_path, providers={name: dict(table)})
    cfg = settings.provider(name)
    harness = cd.harness_for(cfg)
    argv = harness.argv(cfg, settings, "x", cfg.model)
    assert argv[argv.index("--model") + 1] == table["model"]
    assert harness.route(cfg).inject_headers == {"x-goog-api-key": "FAKE-example-key"}
    assert harness.image(cfg, settings.vm) == AGY_TAG


# --- source hygiene --------------------------------------------------------------------


@pytest.mark.parametrize("path", [
    DRIVER, IMAGES / "Containerfile.agy", IMAGES / "subagent-agy", IMAGES / "pins.toml",
], ids=lambda p: p.name)
def test_no_host_path_address_or_key_in_the_p4c_sources(path):
    body = path.read_text(encoding="utf-8")
    assert not HOST_VALUES.search(body), (path.name, HOST_VALUES.search(body))
    assert KEY_ENV not in body


def test_the_driver_marks_the_agy_container_path_experimental_and_immature():
    body = DRIVER.read_text(encoding="utf-8")
    assert re.search(r"(?i)experimental", body)
    assert re.search(r"(?i)matur", body)
