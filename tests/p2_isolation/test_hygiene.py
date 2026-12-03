"""Repository rules for the new module (AGENTS.md rules 2 and 4) and the contract surface."""

from __future__ import annotations

import ast
import re
from pathlib import Path

import subagent.vm as vmmod

SRC = Path(vmmod.__file__).read_text()
FORBIDDEN_PROGRAMS = {"sudo", "pfctl", "launchctl", "su", "doas"}
SPAWNERS = {"run", "Popen", "check_output", "check_call", "call", "system", "execv", "execvp",
            "execve", "execl", "execlp", "posix_spawn", "popen"}


def test_no_machine_specific_values_in_the_module():
    for pattern in (r"100\.106", r"192\.168", r"Tailscale\.app", r"\.omlx/settings"):
        assert not re.search(pattern, SRC), pattern


def test_no_machine_specific_values_anywhere_under_src():
    root = Path(vmmod.__file__).parent
    for path in root.rglob("*.py"):
        text = path.read_text()
        for pattern in (r"100\.106", r"192\.168", r"Tailscale\.app", r"\.omlx/settings"):
            assert not re.search(pattern, text), f"{pattern} in {path}"


def test_no_subprocess_call_names_a_root_tool():
    tree = ast.parse(SRC)
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        func = node.func
        name = func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", "")
        if name not in SPAWNERS:
            continue
        constants = {n.value for n in ast.walk(node)
                     if isinstance(n, ast.Constant) and isinstance(n.value, str)}
        assert not constants & FORBIDDEN_PROGRAMS, (node.lineno, constants)


def test_no_shell_true_anywhere():
    assert "shell=True" not in SRC


def test_the_module_exposes_the_contract_names():
    for name in (
        "IsolationBackend", "AppleContainerBackend", "VmConfig", "VmConfigError", "VmSlot",
        "RunResult", "GateResult", "DestroyReport", "IsolationError", "SpawnRefused",
        "DestroyFailed", "ImageLockError", "REFUSAL_REASONS", "load_image_lock",
        "render_pf_anchor", "render_launchd_plist", "PF_ANCHOR_NAME", "PF_ANCHOR_INSTALL_PATH",
        "PF_PLIST_INSTALL_PATH",
    ):
        assert hasattr(vmmod, name), name


def test_error_types_form_one_family():
    assert issubclass(vmmod.SpawnRefused, vmmod.IsolationError)
    assert issubclass(vmmod.DestroyFailed, vmmod.IsolationError)
    assert issubclass(vmmod.ImageLockError, vmmod.IsolationError)
    assert issubclass(vmmod.VmConfigError, ValueError)
    assert isinstance(vmmod.REFUSAL_REASONS, frozenset)
