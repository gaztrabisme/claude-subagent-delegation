"""Compensating check for TCR-FLK-1: who binds the approval socket, and how it is named.

The background-socket test excludes a new fallback socket as foreign when it is named
a-<pid>-<n>.sock for a pid outside the runner's tree. That is safe only while the
approval socket is bound by the runner process alone and named with that process's own
pid. This folder pins both: an AST check on the bind sites in src/subagent, a check of
the fallback name function, and a live background run whose socket is named for the
runner pid and held by it.
"""

from __future__ import annotations

import ast
import json
import os
import re
import subprocess
import time
import unittest
from pathlib import Path

from tests.loop.helpers import Sandbox, for_drivers, need

SRC = Path(__file__).resolve().parents[2] / "src" / "subagent"
LISTENERS = {"create_unix_listener", "start_unix_server", "open_unix_server",
             "UnixStreamServer", "ThreadingUnixStreamServer", "UnixDatagramServer"}


def _calls(tree):
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            func = node.func
            name = func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", "")
            yield name, node


def test_flk_c1_the_only_unix_listener_is_supervisor_serve_on_its_socket_path():
    """FLK-C1: across src/subagent exactly one call creates a unix listener, inside Supervisor.serve, on self.socket_path."""
    found = []
    for path in sorted(SRC.rglob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for cls in [n for n in ast.walk(tree) if isinstance(n, ast.ClassDef)]:
            for fn in [n for n in cls.body if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))]:
                for name, call in _calls(fn):
                    if name in LISTENERS:
                        found.append((path.relative_to(SRC).as_posix(), cls.name, fn.name,
                                      ast.unparse(call.args[0]) if call.args else ""))
        total = sum(1 for n, _c in _calls(tree) if n in LISTENERS)
        method_hits = sum(1 for f in found if f[0] == path.relative_to(SRC).as_posix())
        assert total == method_hits, f"{path}: a unix listener is created outside a class method"
    assert found == [("guard/supervisor.py", "Supervisor", "serve", "self.socket_path")], found


def test_flk_c2_unix_sockets_are_otherwise_only_connected_never_bound():
    """FLK-C2: AF_UNIX appears in src/subagent only in guard/approval_hook.py (the client) and no `.bind(` is called on a unix socket anywhere."""
    users = []
    for path in sorted(SRC.rglob("*.py")):
        text = path.read_text(encoding="utf-8")
        tree = ast.parse(text)
        if any(isinstance(n, ast.Attribute) and n.attr == "AF_UNIX" for n in ast.walk(tree)):
            users.append(path.relative_to(SRC).as_posix())
    assert users == ["guard/approval_hook.py"], users
    hook = ast.parse((SRC / "guard" / "approval_hook.py").read_text(encoding="utf-8"))
    assert not [c for n, c in _calls(hook) if n == "bind"], "approval_hook binds a socket"


def test_flk_c3_fallback_name_is_a_dash_own_pid_dash_n(monkeypatch, tmp_path):
    """FLK-C3: the fallback approval socket path is a-<this process's pid>-<n>.sock in the per-user directory."""
    from subagent import config

    monkeypatch.setattr(config, "SHORT_SOCKET_ROOT", Path.home() / ".subagent" / "run")
    path = Path(config._approval_socket_path(Path(tempfile_dir()) / "s" / "x.sock"))
    assert re.fullmatch(rf"a-{os.getpid()}-\d+\.sock", path.name), path
    assert path.parent.name == f"subagent-{os.getuid()}", path


def tempfile_dir() -> str:
    import tempfile

    return tempfile.gettempdir()


@need("git", "node", "npm")
class RunnerSocket(Sandbox):
    def test_flk_c4_background_runs_socket_is_named_for_the_runner_pid_and_held_by_it(self):
        """FLK-C4: in a background run the approval socket is a-<runner pid>-<n>.sock and lsof (when usable) shows only the runner tree holding it."""
        from subagent import config as subagent_config
        from subagent.process_tree import descendant_pids

        root = self.node_project()
        uid_dir = subagent_config.SHORT_SOCKET_ROOT / f"subagent-{os.getuid()}"
        code, started = self.delegate(
            "run", "--plan", ".subagent/PLAN.md", "--background", cwd=root, scenario="slow")
        self.assertEqual((code, started["status"]), (0, "started"))
        runner = json.loads((root / ".subagent" / "current.json").read_text())["pid"]
        pattern = re.compile(rf"a-{runner}-\d+\.sock")
        deadline = time.monotonic() + 8
        mine = []
        while time.monotonic() < deadline and not mine:
            mine = [p for p in uid_dir.glob("*") if pattern.fullmatch(p.name) and p.is_socket()]
            time.sleep(0.05)
        self.assertEqual(len(mine), 1, [p.name for p in uid_dir.glob("a-*")])
        tree = {runner, *descendant_pids(runner)}
        try:
            out = subprocess.run(["lsof", "-nP", "-U", "-Fpn"], capture_output=True, text=True,
                                 timeout=10)
        except (OSError, subprocess.SubprocessError):
            out = None
        if out is not None and out.returncode in (0, 1):
            holders, pid = set(), None
            for line in out.stdout.splitlines():
                if line.startswith("p") and line[1:].isdigit():
                    pid = int(line[1:])
                elif line.startswith("n") and line[1:].split(" type=")[0] == str(mine[0]):
                    holders.add(pid)
            if holders:
                self.assertIn(runner, holders)
                self.assertLessEqual(holders, tree)
        code, done = self.delegate("wait", "--timeout", "60", cwd=root)
        self.assertEqual((code, done["status"]), (0, "done"))


for_drivers(RunnerSocket)

if __name__ == "__main__":
    unittest.main()
