"""DRV-1: the epi-only queued-admission barrier and wait_admission path are gone.

`admission_barrier` / `wait_admission` were set by epi only; no kept driver or
kept test path uses them. These tests fail while the API is still in `src/`.
"""

from __future__ import annotations

import ast
import dataclasses
from pathlib import Path

from subagent.providers.base import ProviderCapabilities
from subagent.runs import Agent, Run

QUEUED_ADMISSION = {
    "admission_barrier",
    "wait_admission",
    "admission_ready",
    "admission_error",
}
SRC = Path(__file__).resolve().parents[2] / "src" / "subagent"


def test_provider_capabilities_have_no_admission_barrier():
    assert not hasattr(ProviderCapabilities(), "admission_barrier")


def test_run_has_no_queued_admission_state():
    names = {field.name for field in dataclasses.fields(Run)}
    assert "admission_ready" not in names
    assert "admission_error" not in names


def test_agent_has_no_wait_admission():
    assert not hasattr(Agent, "wait_admission")


def _src_files() -> list[Path]:
    return sorted(path for path in SRC.rglob("*.py") if "__pycache__" not in path.parts)


def _queued_admission_symbols() -> list[str]:
    """Every function/name/attribute/keyword/string that keeps the API alive."""
    hits: list[str] = []
    for path in _src_files():
        relative = path.relative_to(SRC).as_posix()
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            token: str | None = None
            if isinstance(node, ast.FunctionDef) and node.name in QUEUED_ADMISSION:
                token = f"def {node.name}"
            elif isinstance(node, ast.Name) and node.id in QUEUED_ADMISSION:
                token = node.id
            elif isinstance(node, ast.Attribute) and node.attr in QUEUED_ADMISSION:
                token = node.attr
            elif isinstance(node, ast.keyword) and node.arg in QUEUED_ADMISSION:
                token = node.arg
            elif (isinstance(node, ast.Constant) and isinstance(node.value, str)
                  and node.value in QUEUED_ADMISSION):
                token = node.value
            if token is not None:
                hits.append(f"{relative}:{node.lineno}: {token}")
    return hits


def test_src_has_no_queued_admission_symbols():
    hits = _queued_admission_symbols()
    assert hits == [], hits
