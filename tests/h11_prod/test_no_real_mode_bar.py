"""Guard: `src/subagent/graph` has no real-mode bar and no real-mode opt-in, and cannot gain one unnoticed.

The heuristic (see SPEC.md) is a scan of every module under src/subagent/graph for the names the two
harness bars use (`real_barred`, `REAL_BAR`, "real mode is barred", ...) and for the shapes an opt-in
takes (an argparse option or an environment variable whose name says real/unbar/allow/enable/force/
override/bypass/unlock/lift/opt-in). The expected set of findings is empty. A change that adds a bar or
an opt-in turns this test red; the owner of that change adds tests that exercise it, then records the
site in KNOWN_SITES below through a test change request, which is the "with a test" the decision requires.
"""

from __future__ import annotations

import ast
import re
import textwrap
from pathlib import Path

from ._helpers import SRC_GRAPH

# Sites reviewed and covered by their own tests. Empty on purpose: the production graph path has no bar.
KNOWN_SITES: frozenset[str] = frozenset()

BAR_NAME = re.compile(r"real[_ -]?(mode|bar|dispatch)|barred|unbar|opt[_ -]?in|until package|n3f",
                      re.IGNORECASE)
OPTION_WORD = re.compile(r"real|unbar|allow|enable|force|override|bypass|unlock|lift|opt[-_]?in|"
                         r"i[-_]know|yes|danger|unsafe|live", re.IGNORECASE)
ENV_WORD = OPTION_WORD
ADD_ARGUMENT = "add_argument"


def _findings(path: str, source: str) -> list[str]:
    tree = ast.parse(source)
    out: list[str] = []

    def hit(node: ast.AST, why: str, text: str) -> None:
        out.append(f"{path}:{getattr(node, 'lineno', 0)}: {why}: {text!r}")

    for node in ast.walk(tree):
        names: list[str] = []
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            names.append(node.name)
        elif isinstance(node, ast.Name):
            names.append(node.id)
        elif isinstance(node, ast.Attribute):
            names.append(node.attr)
        elif isinstance(node, ast.arg):
            names.append(node.arg)
        for name in names:
            if BAR_NAME.search(name):
                hit(node, "bar-like name", name)
        if (isinstance(node, ast.Constant) and isinstance(node.value, str)
                and len(node.value) < 200 and BAR_NAME.search(node.value)):
            hit(node, "bar-like text", node.value)
        if isinstance(node, ast.Call):
            func = node.func
            callee = func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", "")
            if callee == ADD_ARGUMENT:
                for arg in node.args:
                    if (isinstance(arg, ast.Constant) and isinstance(arg.value, str)
                            and OPTION_WORD.search(arg.value)):
                        hit(node, "opt-in-like command-line option", arg.value)
                for kw in node.keywords:
                    if kw.arg == "dest" and isinstance(kw.value, ast.Constant) and OPTION_WORD.search(
                            str(kw.value.value)):
                        hit(node, "opt-in-like option dest", kw.value.value)
            if callee in ("get", "getenv", "pop") and node.args:
                first = node.args[0]
                target = ast.unparse(func.value) if isinstance(func, ast.Attribute) else ""
                if (("environ" in target or callee == "getenv") and isinstance(first, ast.Constant)
                        and isinstance(first.value, str) and ENV_WORD.search(first.value)):
                    hit(node, "opt-in-like environment variable", first.value)
        if isinstance(node, ast.Subscript) and "environ" in ast.unparse(node.value):
            key = node.slice
            if isinstance(key, ast.Constant) and isinstance(key.value, str) and ENV_WORD.search(
                    key.value):
                hit(node, "opt-in-like environment variable", key.value)
    return out


def scan_graph_package(root: Path = SRC_GRAPH) -> list[str]:
    found: list[str] = []
    for path in sorted(root.rglob("*.py")):
        found += _findings(path.relative_to(root).as_posix(), path.read_text(encoding="utf-8"))
    return found


def test_the_scanner_sees_the_whole_graph_package():
    files = sorted(SRC_GRAPH.rglob("*.py"))
    names = {f.name for f in files}
    assert {"cli.py", "worker.py", "registry_dispatcher.py", "admission.py", "ledger.py",
            "activities.py"} <= names
    assert len(files) >= 20


def test_the_scanner_catches_each_shape_a_bar_or_opt_in_takes():
    """Non-vacuity: the heuristic must flag the shapes it exists for, taken from the harness bars."""
    samples = {
        "name": "def real_barred(cfg):\n    return True\n",
        "constant": 'REAL_BAR = "real mode is barred until package N3f merges"\n',
        "text": 'print("real mode is barred", file=sys.stderr)\n',
        "option": 'p.add_argument("--allow-real", action="store_true")\n',
        "dest": 'p.add_argument("--x", dest="enable_live")\n',
        "environ_get": 'import os\nos.environ.get("SUBAGENT_GRAPH_REAL")\n',
        "environ_index": 'import os\nos.environ["UNLOCK_GRAPH"]\n',
        "getenv": 'import os\nos.getenv("GRAPH_OPT_IN")\n',
    }
    for label, source in samples.items():
        assert _findings("sample.py", textwrap.dedent(source)), f"scanner missed the {label} shape"


def test_the_scanner_does_not_flag_ordinary_graph_code():
    clean = textwrap.dedent('''
        import os
        def realpath_of(p):
            return os.path.realpath(p)
        parser.add_argument("--dispatcher", choices=("registry", "fake"), default="registry")
        os.environ.get("HOME")
    ''')
    assert _findings("clean.py", clean) == []


def test_src_graph_has_no_real_mode_bar_or_opt_in():
    found = [f for f in scan_graph_package() if f not in KNOWN_SITES]
    assert not found, (
        "src/subagent/graph gained a real-mode bar or opt-in. Production graph runs are real mode by "
        "construction; a bar or opt-in needs its own tests (and an entry in KNOWN_SITES through a test "
        "change request):\n" + "\n".join(found))


def test_the_worker_command_exposes_no_option_beyond_the_reviewed_set():
    from . import test_worker_cli

    parser = test_worker_cli._worker_parser()
    options = {opt for action in parser._actions for opt in action.option_strings}
    assert options == {"-h", "--help", "--json", "--dispatcher", "--fake-script", "--max-tasks",
                       "--address", "--state-dir", "--task-queue-prefix"}


def test_no_graph_module_reads_an_environment_variable_that_could_switch_mode():
    """Every environment read in the package is by name; list them so a new one is a visible change."""
    names: set[str] = set()
    for path in SRC_GRAPH.rglob("*.py"):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Call) and node.args and isinstance(node.args[0], ast.Constant):
                func = node.func
                target = ast.unparse(func.value) if isinstance(func, ast.Attribute) else ""
                callee = func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", "")
                if (("environ" in target and callee in ("get", "pop", "setdefault"))
                        or callee == "getenv") and isinstance(node.args[0].value, str):
                    names.add(node.args[0].value)
    assert names == {"TEMPORAL_BIN"}, sorted(names)
