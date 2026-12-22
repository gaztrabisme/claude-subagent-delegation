"""Offline readiness checks for a real linked worktree and a stubbed container CLI."""

import dataclasses
import importlib
import json
from pathlib import Path

import anyio
import pytest

from subagent import cli, config
from subagent.runs import Registry

from .conftest import LANE


@pytest.fixture
def isolated(tmp_path, monkeypatch, worktree):
    monkeypatch.setattr("sys.platform", "darwin")
    monkeypatch.setenv(config.CONFIG_ENV, str(tmp_path / "subagent.toml"))
    monkeypatch.chdir(worktree)
    return {"package_repos": [str(tmp_path / "main-repo")]}


def doctor(capsys, workspace):
    assert cli.main(["--root", str(workspace), "doctor", "--no-probe", "--json"]) == 0
    return json.loads(capsys.readouterr().out)


def listed(settings, monkeypatch):
    settings = dataclasses.replace(settings, workspace=Path.cwd())
    module = importlib.import_module("subagent.mcp_server")
    registry = Registry.from_settings(settings, start_reaper=False)
    monkeypatch.setattr(module, "registry", registry)
    monkeypatch.setattr(module, "settings", settings)
    try:
        return anyio.run(module.list_agents)["providers"][0]
    finally:
        registry.shutdown()


def test_registered_workspace_needs_no_host_worker_binary(
    isolated, make_lane_settings, worktree, lane_env, capsys, monkeypatch
):
    settings = make_lane_settings(vm=isolated)
    result = doctor(capsys, worktree)
    assert result["workspace"]["accepted"] and result["ok"]
    provider = result["providers"][0]
    assert provider["binary"] == settings.vm.container_bin
    assert provider["binary_ok"]
    assert provider["setup_ready"] and provider["workspace_accepted"]
    assert provider["verify_image"] == settings.vm.image_tag
    view = listed(settings, monkeypatch)
    assert view["name"] == LANE and view["available"] and view["setup_ready"]
    assert lane_env.worker_runs() == []


def test_refused_main_and_unregistered_linked_worktrees(
    isolated, make_lane_settings, tmp_path, worktree, monkeypatch, capsys
):
    make_lane_settings(vm=isolated)
    report = doctor(capsys, tmp_path / "main-repo")
    assert not report["ok"] and not report["workspace"]["accepted"]
    assert "worktree_is_main_checkout" in report["workspace"]["reason"]
    settings = make_lane_settings()
    report = doctor(capsys, worktree)
    assert not report["ok"] and not report["workspace"]["accepted"]
    assert "package_repos" in report["workspace"]["reason"]
    view = listed(settings, monkeypatch)
    assert not view["workspace_accepted"] and not view["setup_ready"]
    assert "worktree_not_registered" in view["workspace_reason"]


def test_missing_api_key_is_unavailable_even_for_registered_target(
    isolated, make_lane_settings, worktree, monkeypatch, capsys
):
    settings = make_lane_settings(vm=isolated)
    monkeypatch.delenv("P3_UPSTREAM_KEY")
    report = doctor(capsys, worktree)
    assert report["workspace"]["accepted"] and not report["ok"]
    for view in [listed(settings, monkeypatch), report["providers"][0]]:
        assert not view["available"] and not view["setup_ready"]
        assert "P3_UPSTREAM_KEY" in view["reason"]


def test_unlocked_verifier_is_reported_before_any_worker(
    isolated, make_lane_settings, worktree, tmp_path, lane_env, capsys
):
    make_lane_settings(vm=isolated)
    (tmp_path / "vm_images.lock").write_text("{}")
    report = doctor(capsys, worktree)
    assert not report["ok"] and report["workspace"]["accepted"]
    assert "image_unlocked" in report["providers"][0]["setup_reason"]
    assert lane_env.worker_runs() == []


@pytest.mark.parametrize("kind", ["missing", "untracked", "symlink", "linked_parent"])
def test_verify_only_requires_safe_tracked_files(
    kind, isolated, make_lane_settings, tmp_path, worktree, capsys, monkeypatch
):
    path = worktree / "tests/test_a.py"
    if kind == "untracked":
        path = worktree / "tests/test_other.py"
        path.touch()
    elif kind == "linked_parent":
        moved = tmp_path / "moved-tests"
        path.parent.rename(moved)
        path.parent.symlink_to(moved, target_is_directory=True)
    else:
        path.unlink()
        if kind == "symlink":
            path.symlink_to(worktree / "src/a.py")
    rel = path.relative_to(worktree).as_posix()
    settings = make_lane_settings(vm={**isolated, "verify_only": [rel], "copy_in_allow": ["**"]})
    report = doctor(capsys, worktree)
    assert not report["ok"] and report["workspace"]["accepted"]
    for view in [listed(settings, monkeypatch), report["providers"][0]]:
        assert not view["setup_ready"]
        assert "verify_only" in view["setup_reason"] and rel in view["setup_reason"]


def test_verify_only_ready_with_registered_file(isolated, make_lane_settings, worktree, capsys):
    make_lane_settings(vm={**isolated, "verify_only": ["tests/test_a.py"]})
    assert doctor(capsys, worktree)["ok"]
