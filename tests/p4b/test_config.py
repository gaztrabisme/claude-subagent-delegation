"""Config: container isolation for {claude, antigravity, dsh}; a per-provider `worker_image`."""

from __future__ import annotations

import pytest

from subagent.config import ConfigError
from tests.conftest import make_settings

from .conftest import LANE, NODE_TAG, agy_provider, container_provider, dsh_provider


@pytest.mark.parametrize("table", [container_provider, agy_provider, dsh_provider],
                         ids=["claude", "antigravity", "dsh"])
def test_container_isolation_loads_for_the_three_container_drivers(tmp_path, table):
    from subagent.container_driver import is_container_lane

    settings = make_settings(tmp_path, providers={LANE: table()})
    assert is_container_lane(settings.provider(LANE)) is True


@pytest.mark.parametrize("driver", ["grok"])  # v2.1: codex has a container lane
def test_any_other_driver_with_container_isolation_is_a_config_error(tmp_path, driver):
    table = {"driver": driver, "isolation": "container", "binary": "/nonexistent/x",
             "model": "m1"}
    with pytest.raises(ConfigError, match="isolation"):
        make_settings(tmp_path, providers={LANE: table})


@pytest.mark.parametrize("table", [agy_provider, dsh_provider], ids=["antigravity", "dsh"])
def test_host_isolation_still_loads_for_the_reviewer_drivers(tmp_path, table):
    from subagent.container_driver import is_container_lane

    settings = make_settings(tmp_path, providers={LANE: table(isolation="host")})
    assert is_container_lane(settings.provider(LANE)) is False


@pytest.mark.parametrize("table", [container_provider, agy_provider, dsh_provider],
                         ids=["claude", "antigravity", "dsh"])
def test_worker_image_is_kept_on_the_provider(tmp_path, table):
    from subagent.container_driver import worker_image_tag

    settings = make_settings(tmp_path, providers={LANE: table(worker_image=NODE_TAG)})
    cfg = settings.provider(LANE)
    assert cfg.extra.get("worker_image") == NODE_TAG
    assert worker_image_tag(cfg, settings.vm) == NODE_TAG


def test_without_worker_image_the_worker_uses_the_vm_image(tmp_path):
    from subagent.container_driver import worker_image_tag

    settings = make_settings(tmp_path, providers={LANE: container_provider()})
    cfg = settings.provider(LANE)
    assert "worker_image" not in cfg.extra
    assert worker_image_tag(cfg, settings.vm) == settings.vm.image_tag


@pytest.mark.parametrize(
    "value",
    ["sha256:" + "a" * 64, "name@sha256:" + "a" * 64, "", "has space:v1", "--rm", 7, True,
     ["subagent-node:v1"]],
)
def test_worker_image_must_be_a_tag_never_a_digest(tmp_path, value):
    with pytest.raises(ConfigError, match="worker_image"):
        make_settings(tmp_path, providers={LANE: container_provider(worker_image=value)})


def test_worker_image_does_not_change_the_verify_image(tmp_path):
    from subagent.container_driver import verify_image_tag

    settings = make_settings(tmp_path, providers={LANE: container_provider(worker_image=NODE_TAG)})
    cfg = settings.provider(LANE)
    assert verify_image_tag(cfg, settings.vm) == settings.vm.image_tag
