"""The command line and environment a container worker gets (CONTRACT section 3)."""

from __future__ import annotations

import re

from tests.conftest import make_settings

from .conftest import LANE, UPSTREAM_KEY, container_provider

CREDENTIAL_NAME = re.compile(r"(KEY|TOKEN|SECRET|PASSWORD|PASSWD|CREDENTIAL|AUTH)", re.I)


def _lane(tmp_path):
    settings = make_settings(tmp_path, providers={LANE: container_provider()})
    return settings, settings.provider(LANE)


def _pair(argv, name):
    assert name in argv, f"{name} missing from {argv}"
    return argv[argv.index(name) + 1]


def test_argv_is_the_in_image_claude_with_stream_json(tmp_path):
    from subagent.container_driver import worker_argv

    settings, cfg = _lane(tmp_path)
    argv = worker_argv(cfg, settings, "do the thing", "m1")
    assert argv[0] == "claude"
    assert _pair(argv, "-p") == "do the thing"
    assert _pair(argv, "--output-format") == "stream-json"
    assert _pair(argv, "--model") == "m1"
    assert _pair(argv, "--max-turns") == str(cfg.max_steps)
    assert "--verbose" in argv
    assert "--dangerously-skip-permissions" in argv
    assert "--strict-mcp-config" in argv
    assert _pair(argv, "--setting-sources") == ""


def test_argv_has_no_host_guard_hook_and_no_host_path(tmp_path):
    from subagent.container_driver import worker_argv

    settings, cfg = _lane(tmp_path)
    argv = worker_argv(cfg, settings, "do the thing", "m1")
    assert "--settings" not in argv
    assert not [a for a in argv if str(tmp_path) in a or str(settings.session_root) in a]
    assert not [a for a in argv if "guard" in a.lower() and a != "do the thing"]


def test_argv_honours_the_step_cap_and_resume(tmp_path):
    from subagent.container_driver import worker_argv

    settings, cfg = _lane(tmp_path)
    argv = worker_argv(cfg, settings, "next", "m1", resume="sess-7", max_steps=5)
    assert _pair(argv, "--max-turns") == "5"
    assert _pair(argv, "--resume") == "sess-7"
    assert "--resume" not in worker_argv(cfg, settings, "next", "m1")


def test_env_holds_no_credential_of_any_kind(tmp_path, monkeypatch):
    from subagent.container_driver import worker_env

    monkeypatch.setenv("P3_UPSTREAM_KEY", UPSTREAM_KEY)
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-hostsecret-111")
    monkeypatch.setenv("GITHUB_TOKEN", "ghp_hostsecret444")
    settings, cfg = _lane(tmp_path)
    env = worker_env(cfg, settings)
    assert isinstance(env, dict)
    assert not [k for k in env if CREDENTIAL_NAME.search(k)]
    blob = "\n".join(f"{k}={v}" for k, v in env.items())
    assert UPSTREAM_KEY not in blob
    assert "hostsecret" not in blob
    assert str(tmp_path) not in blob
