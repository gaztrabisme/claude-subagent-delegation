"""Provider config opt-in: `isolation = "container"` (CONTRACT section 2)."""

from __future__ import annotations

import pytest

from subagent.config import ConfigError
from tests.conftest import make_settings

from .conftest import LANE, NODE_TAG, container_provider


def _lane(tmp_path, **over):
    settings = make_settings(tmp_path, providers={LANE: container_provider(**over)})
    return settings, settings.provider(LANE)


def test_container_isolation_is_recognised(tmp_path):
    from subagent.container_driver import is_container_lane

    _, cfg = _lane(tmp_path)
    assert is_container_lane(cfg) is True


def test_default_and_host_lanes_are_not_container_lanes(tmp_path):
    from subagent.container_driver import is_container_lane

    (tmp_path / "a").mkdir()
    _, default = _lane(tmp_path / "a", isolation=None)
    assert is_container_lane(default) is False
    (tmp_path / "b").mkdir()
    _, host = _lane(tmp_path / "b", isolation="host")
    assert is_container_lane(host) is False


@pytest.mark.parametrize("value", ["vm", "docker", "", "Container", 1, True, ["container"]])
def test_unknown_isolation_values_are_refused_at_load(tmp_path, value):
    with pytest.raises(ConfigError, match="isolation"):
        _lane(tmp_path, isolation=value)


def test_container_isolation_is_only_for_the_claude_driver(tmp_path):
    # v2.1: codex has a container lane too (tests/v21_login); grok still has none.
    table = {"driver": "grok", "isolation": "container", "binary": "/nonexistent/x"}
    with pytest.raises(ConfigError, match="isolation"):
        make_settings(tmp_path, providers={LANE: table})


def test_verify_image_defaults_to_the_vm_image(tmp_path):
    from subagent.container_driver import verify_image_tag

    settings, cfg = _lane(tmp_path)
    assert verify_image_tag(cfg, settings.vm) == settings.vm.image_tag


def test_verify_image_names_a_second_locked_image(tmp_path):
    from subagent.container_driver import verify_image_tag

    settings, cfg = _lane(tmp_path, verify_image=NODE_TAG)
    assert verify_image_tag(cfg, settings.vm) == NODE_TAG


@pytest.mark.parametrize(
    "value",
    ["sha256:" + "a" * 64, "name@sha256:" + "a" * 64, "", "has space:v1", "--rm", 7],
)
def test_verify_image_must_be_a_tag_never_a_digest(tmp_path, value):
    with pytest.raises(ConfigError, match="verify_image"):
        _lane(tmp_path, verify_image=value)
