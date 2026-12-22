"""A failed local endpoint must not reach worker execution or allocate a slot."""

import json
import os
import subprocess

import pytest

from subagent import config, health, readiness
from subagent.runs import COMPLETED, FAILED

from .conftest import LANE, container_provider
from .test_container_run import go


def lane(make_lane_settings, **opts):
    return make_lane_settings(provider=container_provider(
        local=True, health={"kind": "llamacpp", **opts},
    ))


@pytest.mark.parametrize("kind,reply", [
    ("llamacpp", None), ("llamacpp", (503, b"loading")),
    ("omlx", (401, b"")), ("omlx", (200, b'{"status":"bad"}')),
    ("http", (429, b"")),
])
def test_refused_before_slot_or_worker(
    tmp_path, make_lane_settings, lane_env, proxy, worktree, monkeypatch, kind, reply,
):
    settings = lane(make_lane_settings, kind=kind, url="http://service.invalid/status")
    monkeypatch.setattr(health, "_http_get", lambda *args: reply)
    monkeypatch.setattr("subagent.vm.AppleContainerBackend.create",
                        lambda *a, **kw: pytest.fail("allocated a VM on failed health"))
    run, _ = go(tmp_path, settings, worktree)
    assert run.state == FAILED and run.finish_reason == "refused"
    assert "health_failed" in run.error
    assert not lane_env.worker_runs() and not proxy.started


@pytest.mark.parametrize("payload", [None, {}, {"data": 0}, {"data": [None]},
                                     {"data": [{"id": "m10"}]}])
def test_required_model_fails_closed(
    tmp_path, make_lane_settings, lane_env, worktree, monkeypatch, payload,
):
    settings = lane(make_lane_settings, require_model=True)
    monkeypatch.setattr(health, "_http_get", lambda *args: (200, json.dumps(payload).encode()))
    run, _ = go(tmp_path, settings, worktree)
    assert run.state == FAILED and "requested model unavailable" in run.error
    assert not lane_env.worker_runs()


def test_owner_launch_only_once_and_wait_for_authenticated_catalog(
    tmp_path, make_lane_settings, lane_env, worktree, monkeypatch,
):
    settings = lane(make_lane_settings, start_command="/owner/bin/start",
                    cold_load_seconds=2, require_model=True)
    replies = iter([None, (503, b""), (200, b"{}"), (200, b'{"data":[{"id":"m1"}]}')])
    starts = []

    def get(url, headers=None):
        if url.endswith("/v1/models"):
            assert headers and "Authorization" in headers
        return next(replies)

    monkeypatch.setattr(health, "_http_get", get)
    monkeypatch.setattr(readiness, "_start_local", lambda *a: starts.append(a) or True)
    readiness.container_setup(settings, worktree)
    assert not starts
    run, _ = go(tmp_path, settings, worktree)
    assert run.state == COMPLETED, run.error
    assert len(starts) == len(lane_env.worker_runs()) == 1
    assert starts[0][2] <= 2


@pytest.mark.parametrize("response,cancelled,remaining", [
    ((503, b""), False, 10), (None, True, 10), (None, False, 0),
])
def test_no_start_when_existing_listener_or_cancelled(
    tmp_path, make_lane_settings, monkeypatch, response, cancelled, remaining,
):
    cfg = lane(make_lane_settings, start_command="/owner/start",
               cold_load_seconds=2).providers[LANE]
    monkeypatch.setattr(readiness, "_start_local", lambda *args: pytest.fail("unexpected start"))
    monkeypatch.setattr(health, "_http_get", lambda *args: response)
    assert not readiness.container_admission(
        cfg, tmp_path, cfg.model, remaining=lambda: remaining, cancelled=lambda: cancelled,
    ).ok


def test_start_command_is_owner_only(tmp_path):
    with pytest.raises(config.ConfigError, match="owner-only"):
        config.check_project_layer({"providers": {"local": {"health": {
            "start_command": "/owner/start",
        }}}}, tmp_path / ".subagent/config.toml")
    for attrs in ({}, {"local": False}, {"base_url": None}):
        with pytest.raises(config.ConfigError, match="start_command"):
            config._health({"local": True, "base_url": "http://service.invalid",
                            "health": {"kind": "llamacpp", "start_command": "relative",
                                       "cold_load_seconds": 1}, **attrs})


def test_private_owner_launcher_minimal_env_and_timeout(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    root = tmp_path / ".config/subagent/start.d"
    root.mkdir(parents=True)
    launcher = root / "start"
    launcher.write_text("#!/bin/sh\nexit 0\n")
    launcher.chmod(0o700)
    calls = []

    def run(argv, **kwargs):
        calls.append((argv, kwargs))
        if len(calls) > 1:
            raise subprocess.TimeoutExpired(argv, 1)
        return subprocess.CompletedProcess(argv, 0)

    monkeypatch.setattr(subprocess, "run", run)
    ws = tmp_path / "project"
    assert readiness._start_local(str(launcher), ws, 90)
    assert calls[0][0] == [str(launcher)]
    assert calls[0][1]["env"] == {"HOME": str(tmp_path), "PATH": os.defpath}
    assert calls[0][1]["cwd"] == "/" and calls[0][1]["timeout"] == 10
    assert not readiness._start_local(str(launcher), ws, 1)
    assert not readiness._start_local(str(launcher), tmp_path, 1)
    assert not readiness._start_local(str(ws / "start"), ws, 1)
    launcher.chmod(0o722)
    assert not readiness._start_local(str(launcher), ws, 1)
    link = root / "link"
    link.symlink_to(launcher)
    assert not readiness._start_local(str(link), ws, 1)
    assert len(calls) == 2
