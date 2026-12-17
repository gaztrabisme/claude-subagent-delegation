"""Contract pinned for ADLC-Kit's subagent adapter (tools/subagent_handoff.py, SV84-A6 roots).

The adapter refuses a lanes table that lies inside a folder a worker can write. It finds those
folders without calling this package: it reads the same config layers, takes [core]
session_root and every [providers.*] agy_state_dir, adds the defaults below, and treats
<session_root>/agents/<id>/approval.key as the live-agent marker. If one of these changes,
change tools/subagent_handoff.py (_subagent_worker_roots, AGENT_DIR_MARKER) in the same wave.
"""
from __future__ import annotations

from pathlib import Path

import pytest

from subagent import config, providers, runs, sandbox
from subagent.providers import antigravity, claude, codex, dsh
from subagent.providers.base import ProviderConfig
from subagent.runs import _approval_key_file

from .conftest import make_settings


def test_approval_key_name_and_place(tmp_path: Path) -> None:
    settings = make_settings(tmp_path)
    assert _approval_key_file(settings, "a1") == settings.session_root / "agents" / "a1" / "approval.key"


def test_config_layers(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg"))
    monkeypatch.setenv("SUBAGENT_CONFIG", str(tmp_path / "named.toml"))
    assert config.config_paths(tmp_path / "proj") == [
        tmp_path / "xdg" / "subagent" / "config.toml",
        tmp_path / "proj" / ".subagent" / "config.toml",
        tmp_path / "named.toml",
    ]
    monkeypatch.delenv("XDG_CONFIG_HOME")
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    assert config.config_paths(None)[0] == tmp_path / "home" / ".config" / "subagent" / "config.toml"


def test_session_root_key_and_default(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    assert config.load_paths([]).session_root == (tmp_path / "home" / ".subagent" / "sessions").resolve()
    f = tmp_path / "c.toml"
    f.write_text(f'[core]\nsession_root = "{tmp_path / "s"}"\n', encoding="utf-8")
    assert config.load_paths([f]).session_root == (tmp_path / "s").resolve()


def test_agy_state_dir_key_and_default(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))
    assert antigravity.runtime_state_dir(None) == tmp_path / ".gemini" / "antigravity-cli"
    cfg = ProviderConfig(name="g", driver="antigravity", vendor="google", extra={"agy_state_dir": str(tmp_path / "x")})
    assert antigravity.runtime_state_dir(cfg) == tmp_path / "x"
    assert [p for p, _ in sandbox.OWNER_HOME_EXCEPTIONS["antigravity"]] == ["~/.gemini/antigravity-cli"]
    assert all(not v for k, v in sandbox.OWNER_HOME_EXCEPTIONS.items() if k != "antigravity")


@pytest.mark.parametrize("module,driver", [(claude, "claude"), (codex, "codex"), (dsh, "dsh"),
                                           (antigravity, "antigravity")])
def test_every_write_root_is_one_the_adapter_knows(tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
                                                   module, driver) -> None:
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    settings = make_settings(tmp_path)
    ws = tmp_path / "ws"
    ws.mkdir()
    cfg = ProviderConfig(name="p", driver=driver, vendor="x")
    agent = (settings.session_root / "agents" / "a1").resolve()
    known = [agent, antigravity.runtime_state_dir(cfg).resolve()]
    for root in module.sandbox_write_roots(settings, "a1", cfg, ws):
        r = Path(root).resolve()
        assert r == ws.resolve() or any(r.is_relative_to(k) for k in known), (
            f"{driver}: write root {root} is outside what ADLC-Kit's adapter derives")


def test_agy_write_roots_ignore_agy_state_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    settings = make_settings(tmp_path)
    ws = tmp_path / "ws"
    ws.mkdir()
    moved = tmp_path / "moved-agy-state"
    cfg = ProviderConfig(name="g", driver="antigravity", vendor="google",
                         extra={"agy_state_dir": str(moved)})
    roots = [Path(r).resolve() for r in antigravity.sandbox_write_roots(settings, "a1", cfg, ws)]
    assert moved.resolve() not in roots
    assert not any(r.is_relative_to(moved.resolve()) for r in roots)
    agent_dir = settings.session_root / "agents" / "a1"
    with pytest.raises(ValueError):
        sandbox.check_write_roots("antigravity", [moved], workspace=ws, agent_dir=agent_dir)


def test_driver_set_and_server_wrapped_set() -> None:
    assert set(providers.DRIVERS) == {"claude", "codex", "dsh", "grok", "antigravity"}
    assert frozenset({"claude", "antigravity"}) == runs._SERVER_WRAPPED_DRIVERS
