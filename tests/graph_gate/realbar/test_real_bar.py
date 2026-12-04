"""Temporary safety bar (until package N3f): the CLI entry points cannot start real dispatch.

The bar lives in main(), not in Gate/Demo (in-process construction keeps working), and nothing
(environment variable or flag) lifts it.
"""

from __future__ import annotations

import ast
import contextlib
import os
import re
import signal
import subprocess
import sys
from pathlib import Path

from ..n1b._util import DEMO, ORCH, ps
from ..n3._common import Shim, make_gate, setup_env
from ..n3b.test_n3_residuals import _registry_demo

MSG = "real mode is barred"
OVERRIDE = re.compile(r"allow|enable|force|unbar|override|bypass|unlock|lift|i[-_]know|yes",
                      re.IGNORECASE)
CHILD = re.compile(r"temporal|gate_worker|gate_dispatch|graph worker|run_demo|orchestrate",
                   re.IGNORECASE)


def _run(argv, tmp_path, cwd):
    home = tmp_path / "home"
    home.mkdir(exist_ok=True)
    env = {"HOME": str(home), "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
           "LANG": "C.UTF-8"}
    proc = subprocess.Popen([sys.executable, *argv], stdout=subprocess.PIPE,
                            stderr=subprocess.PIPE, text=True, env=env, cwd=str(cwd),
                            start_new_session=True)
    try:
        out, err = proc.communicate(timeout=10)
    except subprocess.TimeoutExpired:
        os.killpg(proc.pid, signal.SIGKILL)  # a barred entry point exits at once
        out, err = proc.communicate()
        return subprocess.CompletedProcess(argv, -9, out, err + "\nTIMEOUT after 10 s")
    return subprocess.CompletedProcess(argv, proc.returncode, out, err)


def _children() -> dict[int, str]:
    return {pid: cmd for pid, _pp, cmd in ps()
            if CHILD.search(cmd) and pid != os.getpid() and "ps -axeww" not in cmd}


def _stray(before: dict[int, str]) -> list[str]:
    """New gate/demo/temporal processes since `before`; they are killed so a FAIL leaks none."""
    new = {p: c for p, c in _children().items() if p not in before}
    for pid in new:
        with contextlib.suppress(OSError):
            os.kill(pid, signal.SIGKILL)
    return list(new.values())


def test_orchestrate_real_is_barred(tmp_path):
    root = tmp_path / "runroot-orch-marker"
    before = _children()
    r = _run([str(ORCH), "--dispatch", "real", "--run-root", str(root)], tmp_path, tmp_path)
    stray = _stray(before)  # first: kills whatever a failing run left behind
    assert r.returncode != 0, f"real dispatch exited 0; output: {r.stdout[-300:]}"
    assert MSG in (r.stdout + r.stderr), f"no bar message; got: {(r.stdout + r.stderr)[-300:]}"
    assert not stray, f"a child process was started: {stray[:2]}"
    if root.exists():
        assert not any(root.iterdir()), f"run dir not empty: {list(root.iterdir())}"


def test_demo_registry_is_barred(tmp_path):
    before = _children()
    r = _run([str(DEMO), "--dispatcher", "registry"], tmp_path, tmp_path)
    stray = _stray(before)  # first: kills whatever a failing run left behind
    assert r.returncode != 0, f"registry dispatcher exited 0; output: {r.stdout[-300:]}"
    assert MSG in (r.stdout + r.stderr), f"no bar message; got: {(r.stdout + r.stderr)[-300:]}"
    assert not stray, f"a child process was started: {stray[:2]}"
    assert not (DEMO.parent / ".runs").exists() or not any(
        p for p in (DEMO.parent / ".runs").iterdir() if str(tmp_path) in p.name), "run dir made"


def test_gate_class_construction_not_barred(tmp_path, monkeypatch):
    setup_env(tmp_path, monkeypatch, {"RB_KEY": "realbar-sentinel-1a2b3c4d5e6f"})
    shim = Shim()
    try:
        _mod, gate = make_gate(tmp_path, monkeypatch, "real", shim, "rb")
    except SystemExit as e:  # any exit here must not be the bar
        assert MSG not in str(e), "Gate construction hits the bar; the bar belongs in main()"
        raise
    assert gate is not None


def test_demo_class_construction_not_barred(tmp_path, monkeypatch):
    mod, args, _rec = _registry_demo(tmp_path, monkeypatch, ["RB_KEY2"], "rbd")
    try:
        mod.Demo(args)
    except SystemExit as e:
        assert MSG not in str(e), "Demo construction hits the bar; the bar belongs in main()"
        raise


def _main_node(path: Path) -> ast.FunctionDef:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    return next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "main")


def test_no_override_in_either_main():
    for path in (ORCH, DEMO):
        main = _main_node(path)
        text = ast.get_source_segment(path.read_text(encoding="utf-8"), main)
        assert MSG in text, f"{path.name}: the bar message is not in main()"
        for node in ast.walk(main):
            if isinstance(node, ast.Attribute) and node.attr in {"environ", "getenv"}:
                raise AssertionError(f"{path.name} main() line {node.lineno}: reads the "
                                     "environment; the bar must not be liftable")
            if (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                    and node.func.attr == "add_argument"):
                names = [a.value for a in node.args if isinstance(a, ast.Constant)]
                for n in names:
                    assert not OVERRIDE.search(str(n)), (
                        f"{path.name} main(): argument {n!r} looks like an override")
                for kw in node.keywords:
                    if kw.arg == "dest" and isinstance(kw.value, ast.Constant):
                        assert not OVERRIDE.search(str(kw.value.value))
