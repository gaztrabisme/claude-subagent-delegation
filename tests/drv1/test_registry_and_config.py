"""DRV-1: the four removed drivers are gone from the registry and the config.

These tests fail on the pre-DRV-1 tree because the drivers still resolve and
still load.
"""

from __future__ import annotations

import ast
import importlib
import importlib.util
from pathlib import Path

import pytest

from subagent import config
from subagent.config import ConfigError
from subagent.providers import DRIVERS, for_driver

REMOVED = ("copilot", "gemini", "omp", "epi")
KEPT = ("claude", "codex", "dsh", "grok", "antigravity")
REPO = Path(__file__).resolve().parents[2]


def _write_config(tmp_path: Path, driver: str) -> Path:
    path = tmp_path / f"{driver}.toml"
    path.write_text(
        f'[providers.p]\ndriver = "{driver}"\n'
        f'[core]\nsession_root = "{tmp_path / "sessions"}"\n',
        encoding="utf-8",
    )
    return path


def test_driver_registry_is_exactly_the_five_kept_drivers():
    assert set(DRIVERS) == set(KEPT)
    assert len(DRIVERS) == len(KEPT)


@pytest.mark.parametrize("driver", REMOVED)
def test_for_driver_raises_keyerror_for_removed_driver(driver: str):
    with pytest.raises(KeyError) as exc_info:
        for_driver(driver)
    message = str(exc_info.value)
    assert "unknown driver" in message
    assert driver in message


@pytest.mark.parametrize("driver", KEPT)
def test_for_driver_still_resolves_every_kept_driver(driver: str):
    provider = for_driver(driver)
    assert getattr(provider, "name", None) == driver


def test_unknown_driver_message_keeps_the_old_shape_and_names_only_kept_drivers():
    with pytest.raises(KeyError) as exc_info:
        for_driver("telepathy")
    message = str(exc_info.value)
    assert "unknown driver 'telepathy'" in message
    assert "expected one of" in message
    for name in REMOVED:
        assert name not in message


@pytest.mark.parametrize("module", ["copilot", "gemini", "omp", "omp_config", "epi"])
def test_removed_provider_module_is_not_importable(module: str):
    with pytest.raises(ModuleNotFoundError):
        importlib.import_module(f"subagent.providers.{module}")


def test_epi_only_helper_and_omp_only_hook_are_not_importable():
    # These are not provider modules, but each exists only for a removed driver.
    assert importlib.util.find_spec("subagent.providers.private_files") is None
    assert not (REPO / "src" / "subagent" / "guard" / "omp_hook.ts").exists()


def test_no_source_module_imports_the_epi_private_files_helper():
    """`private_files` had one importer, the deleted epi driver; nothing kept may import it."""
    hits: list[str] = []
    src = REPO / "src" / "subagent"
    for path in sorted(src.rglob("*.py")):
        if "__pycache__" in path.parts:
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            relative = path.relative_to(src).as_posix()
            if isinstance(node, ast.ImportFrom):
                if (node.module or "").split(".")[-1] == "private_files" or any(
                    alias.name == "private_files" for alias in node.names
                ):
                    hits.append(f"{relative}:{node.lineno}")
            elif (isinstance(node, ast.Import)
                  and any(alias.name.split(".")[-1] == "private_files"
                          for alias in node.names)):
                hits.append(f"{relative}:{node.lineno}")
    assert hits == [], hits


@pytest.mark.parametrize("driver", REMOVED)
def test_config_rejects_a_provider_on_a_removed_driver(tmp_path: Path, driver: str):
    path = _write_config(tmp_path, driver)
    with pytest.raises(ConfigError) as exc_info:
        config.load(extra=path)
    message = str(exc_info.value)
    assert "unknown driver" in message
    assert driver in message


def test_a_provider_named_gemini_on_antigravity_still_loads():
    """`gemini` is antigravity's provider name/vendor, not the removed driver."""
    settings = config.load(extra=REPO / "examples" / "config.antigravity.toml")
    cfg = settings.provider("gemini")
    assert cfg.driver == "antigravity"
    assert cfg.vendor == "gemini"


def test_empty_config_still_loads_without_removed_drivers(tmp_path: Path):
    path = tmp_path / "empty.toml"
    path.write_text(
        f'[core]\nsession_root = "{tmp_path / "sessions"}"\n', encoding="utf-8"
    )
    settings = config.load(extra=path)
    assert settings.providers == {}
