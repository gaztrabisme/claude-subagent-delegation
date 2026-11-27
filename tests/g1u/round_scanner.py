"""The G1u `round(` scanner (spec section 4a). Pure functions; the tests import it.

Flags a `round(...)` call whose argument text contains an amount word, outside
`subagent/amounts.py`, unless its first argument is itself a call to an `amounts` helper.
Uses the file list and amount words of the G1t round 2 scanner.
"""

from __future__ import annotations

import ast

from ..g1t_r2.scanner import AMOUNT_WORDS, FILES, ROOT, Hit

HELPERS = frozenset({
    "read_amount", "checked_sum", "read_part", "signed_difference", "checked_signed_sum",
})
AMOUNTS_MODULE = "src/subagent/amounts.py"

__all__ = ["AMOUNT_WORDS", "FILES", "HELPERS", "ROOT", "Hit", "scan_all", "scan_file", "scan_source"]


def _is_amounts_helper_call(node: ast.AST) -> bool:
    if not isinstance(node, ast.Call):
        return False
    f = node.func
    if isinstance(f, ast.Name):
        return f.id in HELPERS
    if isinstance(f, ast.Attribute) and f.attr in HELPERS:
        return ast.unparse(f.value).split(".")[-1] == "amounts"
    return False


class _Scanner(ast.NodeVisitor):
    def __init__(self, rel: str, lines: list[str]) -> None:
        self.rel, self.lines = rel, lines
        self.stack: list[str] = []
        self.hits: list[Hit] = []

    def _scope(self, node) -> None:
        self.stack.append(node.name)
        self.generic_visit(node)
        self.stack.pop()

    visit_ClassDef = visit_FunctionDef = visit_AsyncFunctionDef = _scope

    def visit_Call(self, node: ast.Call) -> None:
        if isinstance(node.func, ast.Name) and node.func.id == "round":
            args = [*node.args, *(k.value for k in node.keywords)]
            text = " ".join(ast.unparse(a) for a in args)
            first_is_helper = bool(node.args) and _is_amounts_helper_call(node.args[0])
            if AMOUNT_WORDS.search(text) and not first_is_helper:
                src = self.lines[node.lineno - 1].strip() if node.lineno <= len(self.lines) else ""
                self.hits.append(Hit(self.rel, ".".join(self.stack) or "<module>", "round-call",
                                     node.lineno, src, ast.unparse(node)))
        self.generic_visit(node)


def scan_source(source: str, rel: str = "snippet.py") -> list[Hit]:
    if rel.replace("\\", "/").endswith(AMOUNTS_MODULE):
        return []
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
