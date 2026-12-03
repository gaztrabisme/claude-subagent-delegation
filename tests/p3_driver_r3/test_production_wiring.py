"""The production Registry gets a caller-owned worktree registry (REVIEW-P3-claude-r2 NOTE 3)."""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from subagent.runs import COMPLETED, FAILED, Registry
from subagent.vm import WorktreeRegistry
from tests.p3_driver.conftest import LANE, wait

SRC = Path(__file__).resolve().parents[2] / "src" / "subagent"


def run_once(registry, worktree):
    try:
        agent = registry.create_agent("p3", worktree, provider=LANE)
        return wait(agent.delegate("do it", "true"))
    finally:
        registry.shutdown()


def test_from_settings_holds_a_registry_even_when_nothing_is_configured(
    make_lane_settings, lane_env
):
    reg = Registry.from_settings(make_lane_settings(), start_reaper=False)
    try:
        assert isinstance(reg.worktrees, WorktreeRegistry)
    finally:
        reg.shutdown()


def test_the_normal_path_refuses_an_unregistered_target(
    make_lane_settings, lane_env, worktree
):
    reg = Registry.from_settings(make_lane_settings(), start_reaper=False)
    run = run_once(reg, worktree)  # a linked worktree, but nobody registered it
    assert run.state == FAILED
    assert "worktree_not_registered" in str(run.error), run.error
    assert lane_env.worker_runs() == []
    assert not (worktree / "src" / "new.py").exists()


def test_the_normal_path_accepts_a_worktree_the_config_registers(
    make_lane_settings, lane_env, worktree
):
    settings = make_lane_settings(vm={"package_worktrees": [str(worktree)]})
    reg = Registry.from_settings(settings, start_reaper=False)
    assert worktree in reg.worktrees
    run = run_once(reg, worktree)
    assert run.state == COMPLETED, (run.state, run.error)


def test_a_run_does_not_register_its_own_workspace(make_lane_settings, lane_env, worktree):
    settings = make_lane_settings(vm={"package_worktrees": [str(worktree)]})
    reg = Registry.from_settings(settings, start_reaper=False)
    other = worktree.parent / "other-worktree"
    other.mkdir()
    (other / ".git").write_text("gitdir: /nonexistent/main/.git/worktrees/other\n")
    (other / "src").mkdir()
    try:
        agent = reg.create_agent("p3", other, provider=LANE)
        run = wait(agent.delegate("do it", "true"))
    finally:
        reg.shutdown()
    assert run.state == FAILED and "worktree_not_registered" in str(run.error)
    assert other not in reg.worktrees


@pytest.mark.parametrize("value", ["relative/path", "", 7, [None], [7], "/abs/but/not/a/list"])
def test_package_worktrees_must_be_a_list_of_absolute_paths(make_lane_settings, lane_env, value):
    with pytest.raises(Exception, match="package_worktrees"):
        make_lane_settings(vm={"package_worktrees": value})


def test_package_worktrees_rejects_a_relative_entry(make_lane_settings, lane_env):
    with pytest.raises(Exception, match="package_worktrees"):
        make_lane_settings(vm={"package_worktrees": ["relative/path"]})


@pytest.mark.parametrize("module", ["mcp_server.py", "core.py"])
def test_the_mcp_and_cli_entry_points_build_their_registry_from_settings(module):
    text = (SRC / module).read_text()
    assert "Registry.from_settings(" in text
    assert not re.search(r"(?<![\w.])Registry\(", text.replace("class Registry", "")), module
