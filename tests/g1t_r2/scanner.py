"""The G1t round 2 per-line scanner (spec section 4). Pure functions; the tests import it."""

from __future__ import annotations

import ast
import re
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]

# The G1t in-scope files, plus all of loop.py and scripts/coord_meter.py.
FILES = [
    "src/subagent/report.py",
    "src/subagent/telemetry/cost.py",
    "bench/run.py",
    "src/subagent/loop/loop.py",
    "src/subagent/config.py",
    "scripts/coord_meter.py",
]

AMOUNT_WORDS = re.compile(
    r"cost|credit|token|usd|price|pricing|cash|amount|monthly|saving|input|output|cache|usage",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class Hit:
    file: str
    qualname: str
    kind: str
    line: int
    source: str  # the physical source line, stripped
    text: str  # the flagged expression's text


def _is_zero(node: ast.AST) -> bool:
    return (
        isinstance(node, ast.Constant)
        and not isinstance(node.value, bool)
        and isinstance(node.value, (int, float))
        and node.value == 0
    )


class _Scanner(ast.NodeVisitor):
    def __init__(self, rel: str, lines: list[str]) -> None:
        self.rel = rel
        self.lines = lines
        self.stack: list[str] = []
        self.hits: list[Hit] = []

    def _qual(self) -> str:
        return ".".join(self.stack) or "<module>"

    def _add(self, kind: str, node: ast.AST, text: str) -> None:
        src = self.lines[node.lineno - 1].strip() if node.lineno <= len(self.lines) else ""
        self.hits.append(Hit(self.rel, self._qual(), kind, node.lineno, src, text))

    def visit_ClassDef(self, node: ast.ClassDef) -> None:
        self.stack.append(node.name)
        self.generic_visit(node)
        self.stack.pop()

    def _func(self, node) -> None:
        self.stack.append(node.name)
        self.generic_visit(node)
        self.stack.pop()

    visit_FunctionDef = _func
    visit_AsyncFunctionDef = _func

    def visit_Call(self, node: ast.Call) -> None:
        f = node.func
        args = " ".join(ast.unparse(a) for a in node.args)
        if isinstance(f, ast.Name) and f.id in ("float", "int") and AMOUNT_WORDS.search(args):
            self._add(f"{f.id}-call", node, ast.unparse(node))
        if (
            isinstance(f, ast.Attribute)
            and f.attr == "get"
            and len(node.args) == 2
            and _is_zero(node.args[1])
            and AMOUNT_WORDS.search(ast.unparse(node.args[0]))
        ):
            self._add("get-zero", node, ast.unparse(node))
        if isinstance(f, ast.Name) and f.id == "sum" and AMOUNT_WORDS.search(args):
            self._add("bare-sum", node, ast.unparse(node))
        self.generic_visit(node)

    def visit_BoolOp(self, node: ast.BoolOp) -> None:
        if isinstance(node.op, ast.Or) and _is_zero(node.values[-1]):
            left = " ".join(ast.unparse(v) for v in node.values[:-1])
            if AMOUNT_WORDS.search(left):
                self._add("or-zero", node, ast.unparse(node))
        self.generic_visit(node)


def scan_source(source: str, rel: str = "snippet.py") -> list[Hit]:
    sc = _Scanner(rel, source.splitlines())
    sc.visit(ast.parse(source))
    return sc.hits


def scan_file(rel: str) -> list[Hit]:
    return scan_source((ROOT / rel).read_text(encoding="utf-8"), rel)


def scan_all() -> list[Hit]:
    out: list[Hit] = []
    for rel in FILES:
        out.extend(scan_file(rel))
    return out
