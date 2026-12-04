"""DRV-1 r2: dead epi/copilot-only code removed under CONTRACT §1.11-§1.14.

These fail now and pass once the contract is implemented.
"""

from __future__ import annotations

import ast
import dataclasses
from pathlib import Path

from subagent.config import Settings
from subagent.providers.base import ProviderCapabilities
from subagent.runs import Registry, Run
from tests.conftest import make_settings

SRC = Path(__file__).resolve().parents[2] / "src" / "subagent"


def _src_files(filenames: set[str] | None = None) -> list[Path]:
    files = sorted(path for path in SRC.rglob("*.py") if "__pycache__" not in path.parts)
    if filenames is None:
        return files
    return [path for path in files if path.name in filenames]


def _identifier_hits(tokens: set[str], *, filenames: set[str] | None = None) -> list[str]:
    hits: list[str] = []
    for path in _src_files(filenames):
        relative = path.relative_to(SRC).as_posix()
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            token: str | None = None
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name in tokens:
                token = node.name
            elif isinstance(node, ast.Name) and node.id in tokens:
                token = node.id
            elif isinstance(node, ast.Attribute) and node.attr in tokens:
                token = node.attr
            elif (
                isinstance(node, (ast.keyword, ast.arg))
                and getattr(node, "arg", None) in tokens
            ):
                token = node.arg
            if token is not None:
                hits.append(f"{relative}:{node.lineno}: {token}")
    return hits


def _function_args(path: Path, name: str) -> set[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name == name:
            args = [*node.args.posonlyargs, *node.args.args, *node.args.kwonlyargs]
            return {arg.arg for arg in args}
    raise AssertionError(f"{path}: no function {name!r}")


def test_confirmed_cancel_path_is_gone():
    assert "confirmed_cancel" not in {
        field.name for field in dataclasses.fields(ProviderCapabilities)
    }
    assert "cancel_pending" not in {field.name for field in dataclasses.fields(Run)}
    assert _identifier_hits({"confirmed_cancel", "cancel_pending"}) == []


def test_mcp_request_id_replay_path_is_gone():
    assert not hasattr(Registry, "request_once")
    assert not hasattr(Registry, "replay_continue")
    assert _identifier_hits({"request_once", "replay_continue"}) == []
    mcp = SRC / "mcp_server.py"
    assert "request_id" not in _function_args(mcp, "delegate")
    assert "request_id" not in _function_args(mcp, "continue_agent")


def test_epi_only_metadata_capability_is_gone():
    assert "metadata" not in {
        field.name for field in dataclasses.fields(ProviderCapabilities)
    }
    assert _identifier_hits({"metadata"}, filenames={"mcp_server.py"}) == []


def test_allow_unguarded_is_gone(tmp_path):
    assert "allow_unguarded" not in {field.name for field in dataclasses.fields(Settings)}
    # The key may still appear in a user's [guard] table; loading must ignore it.
    settings = make_settings(tmp_path, allow_unguarded=True)
    assert not hasattr(settings, "allow_unguarded")
    assert _identifier_hits({"allow_unguarded"}, filenames={"config.py"}) == []
