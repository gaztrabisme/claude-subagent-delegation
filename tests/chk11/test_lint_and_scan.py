"""CHK11 items d, e, f: the g1t amount scan, `ruff check src tests`, the narrow per-file ignore, and
tests/test_provider_hooks.py, each run as the finish line runs them."""

from __future__ import annotations

import ast
import fnmatch
import importlib.util
import shutil
import subprocess
import sys
import tomllib
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
COST = ROOT / "src" / "subagent" / "telemetry" / "cost.py"
AMOUNTS = ROOT / "src" / "subagent" / "amounts.py"
LOCKED_FILE = "tests/cost_offpeak_r2/test_cost_offpeak_r2.py"


def _pytest(*args: str) -> subprocess.CompletedProcess:
    # -p no:cacheprovider: the inner run writes nothing into the worktree.
    return subprocess.run([sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", *args],
                          cwd=ROOT, capture_output=True, text=True, timeout=600)


# ---- d. the g1t scan ---------------------------------------------------------------------------------------


def test_g1t_scan_passes():
    proc = _pytest("tests/g1t/test_scan.py")
    assert proc.returncode == 0, proc.stdout[-4000:] + proc.stderr[-2000:]


def _function(tree: ast.Module, name: str) -> ast.FunctionDef:
    for node in ast.walk(tree):
        if isinstance(node, ast.FunctionDef) and node.name == name:
            return node
    raise AssertionError(f"{name} not found in cost.py")


def test_offpeak_multiplier_reads_through_amounts_without_raw_float():
    tree = ast.parse(COST.read_text())
    func = _function(tree, "_offpeak_multiplier")
    raw = [n.lineno for n in ast.walk(func) if isinstance(n, ast.Call)
           and isinstance(n.func, ast.Name) and n.func.id == "float"]
    assert not raw, f"_offpeak_multiplier still calls float(...) at lines {raw}"

    amount_names = {n.name for n in ast.parse(AMOUNTS.read_text()).body
                    if isinstance(n, ast.FunctionDef)}
    imported: dict[str, str] = {}  # local name -> amounts function name
    module_aliases: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and (node.module or "").endswith("amounts"):
            for alias in node.names:
                imported[alias.asname or alias.name] = alias.name
        if isinstance(node, ast.ImportFrom) and node.module in ("..", "subagent", None):
            for alias in node.names:
                if alias.name == "amounts":
                    module_aliases.add(alias.asname or "amounts")
        if isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name == "subagent.amounts":
                    module_aliases.add(alias.asname or "subagent.amounts")
    used = set()
    for node in ast.walk(func):
        if not isinstance(node, ast.Call):
            continue
        if isinstance(node.func, ast.Name) and imported.get(node.func.id) in amount_names:
            used.add(imported[node.func.id])
        if isinstance(node.func, ast.Attribute) and node.func.attr in amount_names:
            base = ast.unparse(node.func.value)
            if base in module_aliases:
                used.add(node.func.attr)
    assert used, "_offpeak_multiplier does not call any reader from subagent.amounts"


# ---- e. ruff and the per-file ignore -----------------------------------------------------------------------


def _ruff() -> list[str] | None:
    if importlib.util.find_spec("ruff") is not None:
        return [sys.executable, "-m", "ruff"]
    found = shutil.which("ruff")
    return [found] if found else None


def test_ruff_check_src_tests_passes():
    ruff = _ruff()
    if ruff is None:
        pytest.skip("ruff is not installed in this environment (uv sync --group dev installs it)")
    proc = subprocess.run([*ruff, "check", "--no-cache", "src", "tests"], cwd=ROOT,
                          capture_output=True, text=True, timeout=300)
    assert proc.returncode == 0, proc.stdout[-4000:] + proc.stderr[-2000:]


def _lint_table() -> dict:
    return tomllib.loads((ROOT / "pyproject.toml").read_text())["tool"]["ruff"]["lint"]


def test_per_file_ignore_names_only_the_locked_file_and_only_f401():
    lint = _lint_table()
    assert "F401" not in lint.get("ignore", []), "F401 must not be ignored globally"
    pfi = lint.get("per-file-ignores", {})
    assert pfi.get(LOCKED_FILE) == ["F401"], f"expected {LOCKED_FILE!r} = ['F401'], got {pfi.get(LOCKED_FILE)!r}"
    # No other entry (a folder glob, a wider pattern) lifts F401 for that file or its folder.
    for pattern, codes in pfi.items():
        if pattern == LOCKED_FILE or "F401" not in codes:
            continue
        assert not fnmatch.fnmatch(LOCKED_FILE, pattern), f"{pattern!r} also lifts F401 for it"
        assert "cost_offpeak" not in pattern, f"{pattern!r} widens the ignore beyond the one file"
    # The pre-existing broad tests/* entry keeps its old meaning (E501 only).
    assert pfi.get("tests/*") == ["E501"]


# ---- f. the provider-hook test that the over-redaction broke ----------------------------------------------


def test_provider_hooks_pass_unchanged():
    proc = _pytest("tests/test_provider_hooks.py")
    assert proc.returncode == 0, proc.stdout[-4000:] + proc.stderr[-2000:]
