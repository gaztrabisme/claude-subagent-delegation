"""Corrected copy of test_default_and_host_lanes_are_not_container_lanes (it creates tmp_path/a)."""

from __future__ import annotations

from tests.conftest import make_settings
from tests.p3_driver.conftest import LANE, container_provider


def _lane(tmp_path, **over):
    settings = make_settings(tmp_path, providers={LANE: container_provider(**over)})
    return settings, settings.provider(LANE)


def test_default_and_host_lanes_are_not_container_lanes(tmp_path):
    from subagent.container_driver import is_container_lane

    (tmp_path / "a").mkdir()
    _, default = _lane(tmp_path / "a", isolation=None)
    assert is_container_lane(default) is False
    (tmp_path / "b").mkdir()
    _, host = _lane(tmp_path / "b", isolation="host")
    assert is_container_lane(host) is False
