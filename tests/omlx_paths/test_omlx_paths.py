"""Locked acceptance tests OM2-OM3 (safe split): the path is exactly /v1/messages and every
request names the configured model. (OM1, generation parameters, is held elsewhere.) Offline: a fake upstream
on loopback and a fake Claude Code CLI that posts like the real one does.
"""

from __future__ import annotations

import time
from types import SimpleNamespace
from urllib.parse import urlsplit

import pytest

from ._support import (
    SMOKE_MODEL,
    USER_MODEL,
    FakeUpstream,
    forbid_real_omlx,
    load_script,
    write_fake_cli,
    write_user_config,
)

smoke = load_script("smoke_lanes")
harness = load_script("lane_harness")


def _wait(run, timeout=60.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if run.done.wait(0.5):
            return
    raise AssertionError("run did not finish")


def _delegate_path(tmp_path, monkeypatch, upstream) -> None:
    """A normal delegate to a user-configured omlx provider (the owner's fields)."""
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    write_user_config(upstream.url, write_fake_cli(tmp_path))
    ws = tmp_path / "ws"
    ws.mkdir()
    core = {"workspace": str(ws), "default_provider": "omlx", "max_steps": 8,
            "run_timeout": 60.0, "sample_seconds": 5.0}
    server = harness.InProcessServer(tmp_path / "sessions", None, overrides={"core": core}).start()
    try:
        run = server.delegate(provider="omlx", task="say hi", verification="true",
                              workspace=ws, fallback="none", name="om-delegate")
        _wait(run)
        server.close_agent(run.agent_id)
    finally:
        server.stop()


def _smoke_path(tmp_path, monkeypatch, upstream) -> None:
    """scripts/smoke_lanes.py --provider omlx (no --config), the owner's config on disk."""
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    write_user_config(upstream.url, write_fake_cli(tmp_path))
    monkeypatch.setattr(smoke, "OMLX_UPSTREAM", upstream.url)
    from subagent import health

    real_get = health._http_get

    def status_ok(url, headers=None, timeout=health.PROBE_TIMEOUT):
        if urlsplit(url).path == "/api/status":
            return 200, b'{"status": "ok", "loaded_models": []}'
        return real_get(url, headers, timeout)

    monkeypatch.setattr(health, "_http_get", status_ok)
    smoke.main(["--provider", "omlx", "--timeout", "60", "--out", str(tmp_path / "out")])


@pytest.fixture(autouse=True)
def _leave_no_process_state():
    """InProcessServer reconfigures the "sam" logger and adapter proxies are cached
    process-wide; restore both so later tests see what they saw before."""
    import logging

    from subagent import adapter

    log = logging.getLogger("sam")
    saved = (list(log.handlers), log.level, log.propagate)
    yield
    adapter.shutdown()
    log.handlers[:] = saved[0]
    log.setLevel(saved[1])
    log.propagate = saved[2]


@pytest.fixture
def delegated(tmp_path, monkeypatch):
    forbid_real_omlx(monkeypatch)
    with FakeUpstream() as upstream:
        _delegate_path(tmp_path, monkeypatch, upstream)
        yield upstream


@pytest.fixture
def smoked(tmp_path, monkeypatch):
    forbid_real_omlx(monkeypatch)
    with FakeUpstream() as upstream:
        _smoke_path(tmp_path, monkeypatch, upstream)
        yield upstream


def test_om2_delegate_path_is_exactly_v1_messages(delegated):
    """OM2a: a normal delegate reaches the upstream at /v1/messages (query allowed),
    never /v1/v1/messages."""
    assert delegated.messages
    paths = sorted({urlsplit(r["path"]).path for r in delegated.messages})
    assert paths == ["/v1/messages"], paths


def test_om2_smoke_path_is_exactly_v1_messages(smoked):
    """OM2b: the smoke's logging proxy forwards to the upstream at /v1/messages only."""
    assert smoked.messages
    paths = sorted({urlsplit(r["path"]).path for r in smoked.messages})
    assert paths == ["/v1/messages"], paths


def test_om2_smoke_builtin_omlx_base_url_has_no_path_for_the_claude_driver(tmp_path, monkeypatch):
    """OM2c: the base URL the smoke hands a claude-driver omlx child, built from the
    built-in provider table and _proxy_base_url, is an origin with no /v1 path (the
    claude CLI appends /v1/messages itself)."""
    monkeypatch.setenv("HOME", str(tmp_path))
    config = harness.write_provider_config("omlx", directory=tmp_path)
    settings = harness.load_settings(config)
    cfg = settings.providers["omlx"]
    assert cfg.driver == "claude"
    proxy = SimpleNamespace(url="http://127.0.0.1:9000")
    handed = smoke._proxy_base_url(proxy, cfg.base_url)
    assert urlsplit(handed).path in ("", "/"), handed


def test_om3_delegate_requests_name_the_configured_model(delegated):
    """OM3a: every request of a normal delegate, the main one and the CLI's small/fast
    background one, names the configured model."""
    assert delegated.messages
    models = [(r["body"] or {}).get("model") for r in delegated.messages]
    assert models and all(m == USER_MODEL for m in models), models


def test_om3_smoke_requests_name_the_configured_model(smoked):
    """OM3b: through the smoke script every request names the owner's configured model,
    not the built-in table's model."""
    assert smoked.messages
    models = [(r["body"] or {}).get("model") for r in smoked.messages]
    assert models and all(m == USER_MODEL for m in models), (models, SMOKE_MODEL)
