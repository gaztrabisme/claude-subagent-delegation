"""AWAIT-DONE: the server instructions stop telling callers to block on await."""

from __future__ import annotations

import importlib

import pytest

from subagent import config

from ..conftest import make_settings


@pytest.fixture
def text(tmp_path, monkeypatch):
    settings = make_settings(tmp_path)
    monkeypatch.setenv(config.CONFIG_ENV, str(tmp_path / "subagent.toml"))
    module = importlib.import_module("subagent.mcp_server")
    monkeypatch.setattr(module, "settings", settings)
    return module._instructions()


def test_no_instruction_to_block_on_await(text):
    assert "ALWAYS call await immediately after delegate" not in text
    assert "1800 or more" not in text
    assert "well\nabove your client's blocking threshold" not in text


def test_points_to_wait_run_in_the_background(text):
    flat = " ".join(text.split())
    assert "subagent wait-run <run_id>" in flat
    assert "done_file" in flat
    assert "in the background" in flat
    assert "background shell" in flat


def test_short_await_is_the_fallback(text):
    flat = " ".join(text.split())
    assert "short wait_seconds" in flat
