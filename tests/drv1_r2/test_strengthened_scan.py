"""DRV-1 r2: stronger source checks requested by TCR review findings 15-16."""

from __future__ import annotations

import ast
from pathlib import Path

from subagent import sandbox

REMOVED = {"copilot", "gemini", "omp", "epi"}
SRC = Path(__file__).resolve().parents[2] / "src" / "subagent"


def _src_files() -> list[Path]:
    return sorted(path for path in SRC.rglob("*.py") if "__pycache__" not in path.parts)


def test_no_allow_loop_agent_in_src():
    hits: list[str] = []
    for path in _src_files():
        relative = path.relative_to(SRC).as_posix()
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            if isinstance(node, (ast.Name, ast.Attribute)):
                name = node.id if isinstance(node, ast.Name) else node.attr
                if name == "allow_loop_agent":
                    hits.append(f"{relative}:{node.lineno}: allow_loop_agent")
            elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and (
                node.name == "allow_loop_agent"
            ):
                hits.append(f"{relative}:{node.lineno}: def allow_loop_agent")
    assert hits == [], hits


def test_no_omp_config_import_or_reference_in_src():
    hits: list[str] = []
    for path in _src_files():
        relative = path.relative_to(SRC).as_posix()
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom):
                if "omp_config" in (node.module or "").split("."):
                    hits.append(f"{relative}:{node.lineno}: import {node.module}")
                if any(alias.name == "omp_config" for alias in node.names):
                    hits.append(f"{relative}:{node.lineno}: import omp_config")
            elif isinstance(node, ast.Import):
                if any("omp_config" in alias.name.split(".") for alias in node.names):
                    hits.append(f"{relative}:{node.lineno}: import omp_config")
            elif isinstance(node, ast.Name) and node.id == "omp_config":
                hits.append(f"{relative}:{node.lineno}: omp_config")
    assert hits == [], hits


def test_no_omp_secret_name_in_src():
    hits: list[str] = []
    for path in _src_files():
        relative = path.relative_to(SRC).as_posix()
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            if (isinstance(node, ast.Constant) and isinstance(node.value, str)
                    and "SUBAGENT_OMP_API_KEY" in node.value):
                hits.append(f"{relative}:{node.lineno}: {node.value}")
    assert hits == [], hits


def test_no_copilot_model_unavailable_literal_in_src():
    hits: list[str] = []
    for path in _src_files():
        relative = path.relative_to(SRC).as_posix()
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            if (isinstance(node, ast.Constant) and isinstance(node.value, str)
                    and "copilot_model_unavailable" in node.value):
                hits.append(f"{relative}:{node.lineno}: {node.value}")
    assert hits == [], hits


def test_owner_home_exceptions_has_no_removed_driver_key():
    assert not (set(sandbox.OWNER_HOME_EXCEPTIONS) & REMOVED), sandbox.OWNER_HOME_EXCEPTIONS
