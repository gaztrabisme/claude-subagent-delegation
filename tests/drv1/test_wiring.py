"""DRV-1: every dispatch/security table and import is free of the removed drivers."""

from __future__ import annotations

import ast
import importlib
from pathlib import Path

import pytest

from subagent import cli, config, harness, providers, router, runs, sandbox
from subagent.guard import classify
from subagent.providers.base import ProviderConfig

REMOVED = ("copilot", "gemini", "omp", "epi")
KEPT = ("claude", "codex", "dsh", "grok", "antigravity")
SRC = Path(__file__).resolve().parents[2] / "src" / "subagent"

# Identifiers that exist only to wire a removed driver.
REMOVED_IDENTIFIERS = {
    "DRIVER_COPILOT", "DRIVER_GEMINI", "DRIVER_OMP", "DRIVER_EPI",
    "COPILOT_PROVIDER", "GEMINI_PROVIDER", "OMP_PROVIDER", "EPI_PROVIDER",
    "OMP_HOOK", "copilot_driver", "gemini_driver", "omp_driver", "epi_driver",
    "COPILOT_MODEL_UNAVAILABLE",
}

# Literal occurrences that are NOT the removed worker drivers, per CONTRACT §1.9.
ALLOWED_LITERALS = {
    ("install.py", "copilot"), ("install.py", "gemini"),
    ("commands/install.py", "copilot"), ("commands/install.py", "gemini"),
    ("providers/base.py", "gemini"),          # antigravity vendor label
    ("providers/antigravity.py", "gemini"),
    ("guard/classify.py", "gemini"),          # antigravity vendor home
    ("sandbox.py", "gemini"),                 # ~/.gemini/antigravity-cli
    ("container_driver.py", "gemini"),        # antigravity vendor label (P4c)
    ("vm.py", "gemini"),                      # antigravity vendor env names (P4b)
}


def _src_files() -> list[Path]:
    return sorted(path for path in SRC.rglob("*.py") if "__pycache__" not in path.parts)


def test_driver_binary_defaults_have_no_removed_driver():
    assert not (set(cli.DRIVER_BINARY) & set(REMOVED)), cli.DRIVER_BINARY


def test_harness_binary_defaults_have_no_removed_driver():
    assert not (set(harness._DEFAULT_BINARIES) & set(REMOVED)), harness._DEFAULT_BINARIES


def test_runtime_driver_tables_have_no_removed_driver():
    for name in ("_HOOK_DRIVERS", "_PROFILE_DRIVERS", "_SERVER_WRAPPED_DRIVERS"):
        table = getattr(runs, name)
        assert not (set(table) & set(REMOVED)), (name, table)
    # Kept memberships that existed before DRV-1 stay.
    assert {"claude", "codex", "dsh"} <= set(runs._HOOK_DRIVERS)
    assert "antigravity" in runs._PROFILE_DRIVERS
    assert {"claude", "antigravity"} <= set(runs._SERVER_WRAPPED_DRIVERS)


def test_runs_has_no_omp_hook_import_or_protection():
    assert not hasattr(runs, "OMP_HOOK")


def test_sandbox_tables_have_no_removed_driver_and_keep_antigravity():
    assert not (set(sandbox.OS_SANDBOX_DRIVERS) & set(REMOVED))
    assert {"claude", "codex", "dsh", "antigravity"} <= set(sandbox.OS_SANDBOX_DRIVERS)
    assert "omp" not in sandbox.OWNER_HOME_EXCEPTIONS
    assert "antigravity" in sandbox.OWNER_HOME_EXCEPTIONS
    antigravity_paths = [path for path, _reason in sandbox.OWNER_HOME_EXCEPTIONS["antigravity"]]
    assert any(".gemini" in path for path in antigravity_paths)


def test_guard_provider_homes_drop_removed_drivers_but_keep_antigravity_gemini():
    for name in ("copilot", "omp", "epi"):
        assert name not in classify.PROVIDER_HOMES
    assert classify.PROVIDER_HOMES["gemini"] == (".gemini",)


def test_guard_provider_homes_include_dot_gemini_for_an_antigravity_provider(tmp_path):
    from tests.conftest import make_settings

    settings = make_settings(
        tmp_path,
        providers={"gemini": {"driver": "antigravity", "experimental": True}},
    )
    assert ".gemini" in classify.provider_homes(settings)


def test_config_no_longer_injects_the_omp_secret_name(tmp_path):
    settings = config.Settings(
        workspace=tmp_path,
        session_root=tmp_path / "sessions",
        providers={
            "omp": ProviderConfig(name="omp", driver="omp", vendor="omp"),
            "grok": ProviderConfig(name="grok", driver="grok", vendor="grok",
                                   api_key_envs=("XAI_API_KEY",)),
        },
    )
    assert "SUBAGENT_OMP_API_KEY" not in settings.guard_secret_env_names
    assert "XAI_API_KEY" in settings.guard_secret_env_names


def test_router_has_no_copilot_refusal_constant():
    assert not hasattr(router, "COPILOT_MODEL_UNAVAILABLE")


def test_providers_package_exports_no_removed_driver_constants():
    for name in ("DRIVER_COPILOT", "DRIVER_GEMINI", "DRIVER_OMP", "DRIVER_EPI"):
        assert not hasattr(providers, name), name
        assert name not in providers.__all__, name


def test_loop_module_does_not_import_the_copilot_driver():
    loop = importlib.import_module("subagent.loop.loop")
    assert not hasattr(loop, "copilot_driver")
    assert loop._new_loop_agent_id().startswith("loop-")


def test_lane_status_has_no_epi_probe_special_case():
    hits = [hit for hit in _scan_source() if hit.startswith("lane_status.py:")]
    assert not [hit for hit in hits if hit.endswith(": epi")], hits


def test_mcp_server_has_no_epi_native_transcript_branch():
    hits = [hit for hit in _scan_source() if hit.startswith("mcp_server.py:")]
    assert not [hit for hit in hits if hit.endswith(": epi")], hits


def test_mcp_provider_instructions_list_only_configured_kept_drivers(tmp_path, monkeypatch):
    from tests.conftest import make_settings

    mcp_package = pytest.importorskip("mcp.server")
    if not hasattr(mcp_package, "MCPServer"):
        pytest.skip("mcp >= 2.0.0 (MCPServer) is not installed in this interpreter")

    boot = tmp_path / "boot.toml"
    boot.write_text(
        f'[core]\nsession_root = "{tmp_path / "boot-sessions"}"\n\n'
        '[providers.c]\ndriver = "codex"\nbinary = "/nonexistent/codex"\n',
        encoding="utf-8",
    )
    monkeypatch.setenv(config.CONFIG_ENV, str(boot))
    module = importlib.import_module("subagent.mcp_server")
    settings = make_settings(
        tmp_path,
        providers={
            "glm": {"driver": "claude", "base_url": "https://api.z.ai/api/anthropic",
                    "api_key_env": "GLM_API_KEY"},
            "codex": {"driver": "codex"},
        },
    )
    monkeypatch.setattr(module, "settings", settings)
    text = module._provider_instructions(settings)
    assert "driver claude" in text and "driver codex" in text
    assert not any(f"driver {name}" in text for name in REMOVED)


def _scan_source() -> list[str]:
    """Driver-wiring occurrences under src/subagent that DRV-1 must remove."""
    hits: list[str] = []
    for path in _src_files():
        relative = path.relative_to(SRC).as_posix()
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            token: str | None = None
            if isinstance(node, ast.Import):
                if any(part in REMOVED for alias in node.names
                       for part in alias.name.split(".")):
                    token = node.names[0].name
            elif isinstance(node, ast.ImportFrom):
                module_parts = (node.module or "").split(".")
                if any(part in REMOVED for part in module_parts):
                    token = node.module
                for alias in node.names:
                    if alias.name in REMOVED or alias.name in REMOVED_IDENTIFIERS:
                        token = alias.name
            elif isinstance(node, ast.Name):
                if node.id in REMOVED_IDENTIFIERS:
                    token = node.id
            elif isinstance(node, ast.Attribute):
                if node.attr in REMOVED_IDENTIFIERS:
                    token = node.attr
            elif (isinstance(node, ast.Constant) and isinstance(node.value, str)
                  and node.value in REMOVED):
                token = node.value
            if token is None:
                continue
            if (relative, token) in ALLOWED_LITERALS:
                continue
            hits.append(f"{relative}:{node.lineno}: {token}")
    return hits


def test_no_source_file_wires_a_removed_driver_by_name():
    hits = _scan_source()
    assert hits == [], hits
