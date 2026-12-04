"""DRV-1: examples, `subagent init`, `provider add` and CLI listing surfaces."""

from __future__ import annotations

import json
import tomllib
from pathlib import Path

import pytest

from subagent import cli, config
from subagent.commands import init as init_command
from subagent.commands import providers as providers_command

REMOVED = ("copilot", "gemini", "omp", "epi")
KEPT = ("claude", "codex", "dsh", "grok", "antigravity")
REPO = Path(__file__).resolve().parents[2]
EXAMPLES = REPO / "examples"


@pytest.mark.parametrize(
    "name", ["config.copilot.toml", "config.omp.toml", "config.epi.toml"]
)
def test_removed_driver_example_is_gone(name: str):
    assert not (EXAMPLES / name).exists()


def test_no_example_selects_a_removed_driver():
    offenders: list[str] = []
    for path in sorted(EXAMPLES.glob("config.*.toml")):
        data = tomllib.loads(path.read_text(encoding="utf-8"))
        for provider, table in (data.get("providers") or {}).items():
            if isinstance(table, dict) and table.get("driver") in REMOVED:
                offenders.append(f"{path.name}:{provider}={table['driver']}")
    assert offenders == []


def test_full_example_still_loads_and_has_no_removed_driver():
    settings = config.load(extra=EXAMPLES / "config.full.toml")
    assert not any(cfg.driver in REMOVED for cfg in settings.providers.values())


def test_the_antigravity_example_is_not_the_old_gemini_driver():
    data = tomllib.loads((EXAMPLES / "config.antigravity.toml").read_text(encoding="utf-8"))
    assert data["providers"]["gemini"]["driver"] == "antigravity"


@pytest.mark.parametrize("name", REMOVED)
def test_init_from_a_removed_example_refuses(tmp_path: Path, monkeypatch, capsys, name: str):
    monkeypatch.setattr(init_command.shutil, "which", lambda _binary: None)
    dest = tmp_path / f"{name}.toml"
    code = cli.main(["init", "--from", name, "--yes", "--path", str(dest)])
    assert code != 0
    assert not dest.exists()
    assert f"unknown example '{name}'" in capsys.readouterr().err


def test_init_yes_never_emits_a_removed_driver(tmp_path: Path, monkeypatch):
    names = {"claude", "codex", "copilot", "gemini", "grok"}
    monkeypatch.setattr(
        init_command.shutil, "which",
        lambda binary: f"/fake/bin/{binary}" if binary in names else None,
    )
    dest = tmp_path / "config.toml"
    assert cli.main(["init", "--yes", "--path", str(dest)]) == 0
    data = tomllib.loads(dest.read_text(encoding="utf-8"))
    drivers = {
        table.get("driver")
        for table in (data.get("providers") or {}).values()
        if isinstance(table, dict)
    }
    assert not (drivers & set(REMOVED)), drivers


def test_subscription_cli_detection_offers_only_kept_drivers(monkeypatch):
    every = {"claude", "codex", "copilot", "gemini", "grok"}
    monkeypatch.setattr(
        init_command.shutil,
        "which",
        lambda binary: f"/fake/bin/{binary}" if binary in every else None,
    )
    detected = set(init_command.detect_subscription_clis())
    assert detected <= set(KEPT), detected


def test_provider_add_local_endpoint_uses_a_kept_driver(monkeypatch):
    def fake_get(url: str, *args, **kwargs):
        if url.endswith("/v1/models"):
            return 200, b'{"data": [{"id": "model-a"}]}'
        return 404, b""

    monkeypatch.setattr(providers_command.health, "_http_get", fake_get)
    provider, error = providers_command._discover("http://127.0.0.1:8000")
    assert error is None
    assert provider is not None
    assert provider["driver"] in KEPT, provider
    assert provider["driver"] not in REMOVED


def test_doctor_json_names_only_configured_kept_drivers(tmp_path: Path, monkeypatch, capsys):
    path = tmp_path / "config.toml"
    path.write_text(
        f'[core]\nsession_root = "{tmp_path / "sessions"}"\n\n'
        '[providers.c]\ndriver = "codex"\nbinary = "/nonexistent/codex"\n',
        encoding="utf-8",
    )
    monkeypatch.setenv(config.CONFIG_ENV, str(path))
    assert cli.main(["doctor", "--no-probe", "--json"]) == 0
    rows = json.loads(capsys.readouterr().out)["providers"]
    assert {row["driver"] for row in rows} <= set(KEPT)
    assert not any(row["driver"] in REMOVED for row in rows)
