"""G1t section 4: an AST scan that keeps every cost-pipeline read on `subagent.amounts`."""

from __future__ import annotations

import ast
import re
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]

# In-scope files. A value of None scans the whole file; a set of qualnames scans only
# those functions (loop.py: only `_cost_sum`, spec section 2).
SCOPE: dict[str, set[str] | None] = {
    "src/subagent/report.py": None,
    "src/subagent/telemetry/cost.py": None,
    "bench/run.py": None,
    "src/subagent/loop/loop.py": {"_cost_sum"},
    "src/subagent/config.py": None,
}

# (relative file, function qualname) -> reason. Seeded ONLY with uses that are not amounts.
# A cost, credit, token or price read must never be added here.
ALLOWLIST: dict[tuple[str, str], str] = {
    ("src/subagent/report.py", "_ts"):
        "epoch timestamp parsing: float(ts) of a record's ts field, not an amount",
    ("src/subagent/report.py", "_percentile"):
        "percentile of wall/ttft seconds already read through the amount reader; "
        "float(v) only sorts them",
    ("src/subagent/telemetry/cost.py", "_pick_run.distance"):
        "float(r['elapsed_seconds'] or 0.0): wall seconds used to pick the nearest run",
    ("src/subagent/config.py", "_num"):
        "typed knob getter for timeouts, backoffs and counts; prices and caps must not use it "
        "(the behaviour tests cover them)",
    ("src/subagent/config.py", "_provider"):
        "float(_num(...)) around the run_timeout, idle_timeout and no_progress knobs",
    ("src/subagent/config.py", "load_paths"):
        "float(_num(...)) around timeout, backoff, sampling and ratio knobs",
}

# Modules outside this package, listed so a new module cannot slip in unseen.
PENDING_EXCEPTIONS: dict[str, str] = {
    "runs.py": "M-R's open security branches change it",
    "providers/": "M-R's open security branches change it",
    "lane_status.py": "M-R's open security branches change it",
    "graph/": "M-D's track",
}

AMOUNT_WORDS = re.compile(
    r"cost|credit|token|usd|price|pricing|cash|usage|input|output|cache|amount|monthly"
)
# Arguments of a float() call that name an amount are never waived by the allowlist.
FLOAT_AMOUNT_WORDS = re.compile(r"cost|credit|tokens|usd|price|pricing|cash|amount|monthly")
BAD_NAMES = {"_num", "_float", "_to_float"}


@dataclass(frozen=True)
class Hit:
    file: str
    qualname: str
    kind: str
    line: int
    text: str


def _calls_read_amount(fn: ast.AST) -> bool:
    for node in ast.walk(fn):
        if isinstance(node, ast.Call):
            f = node.func
            if (isinstance(f, ast.Name) and f.id == "read_amount") or (
                isinstance(f, ast.Attribute) and f.attr == "read_amount"
            ):
                return True
    return False


class _Scanner(ast.NodeVisitor):
    def __init__(self, rel: str, only: set[str] | None) -> None:
        self.rel = rel
        self.only = only
        self.stack: list[str] = []
        self.hits: list[Hit] = []

    def _qual(self) -> str:
        return ".".join(self.stack) or "<module>"

    def _active(self) -> bool:
        if self.only is None:
            return True
        return any(
            ".".join(self.stack[: i + 1]) in self.only for i in range(len(self.stack))
        )

    def visit_ClassDef(self, node: ast.ClassDef) -> None:
        self.stack.append(node.name)
        self.generic_visit(node)
        self.stack.pop()

    def _func(self, node: ast.FunctionDef | ast.AsyncFunctionDef) -> None:
        self.stack.append(node.name)
        if self._active() and node.name in BAD_NAMES and not _calls_read_amount(node):
            self.hits.append(Hit(self.rel, self._qual(), "num-def", node.lineno, node.name))
        self.generic_visit(node)
        self.stack.pop()

    visit_FunctionDef = _func
    visit_AsyncFunctionDef = _func

    def visit_Call(self, node: ast.Call) -> None:
        if self._active() and isinstance(node.func, ast.Name) and node.func.id == "float":
            args = " ".join(ast.unparse(a) for a in node.args).lower()
            self.hits.append(Hit(self.rel, self._qual(), "float-call", node.lineno, args))
        self.generic_visit(node)

    def visit_BoolOp(self, node: ast.BoolOp) -> None:
        last = node.values[-1]
        if (
            self._active()
            and isinstance(node.op, ast.Or)
            and isinstance(last, ast.Constant)
            and not isinstance(last.value, bool)
            and last.value in (0, 0.0)
        ):
            left = " ".join(ast.unparse(v) for v in node.values[:-1]).lower()
            if AMOUNT_WORDS.search(left):
                self.hits.append(Hit(self.rel, self._qual(), "or-zero", node.lineno, left))
        self.generic_visit(node)


def _scan() -> list[Hit]:
    hits: list[Hit] = []
    for rel, only in SCOPE.items():
        tree = ast.parse((ROOT / rel).read_text(encoding="utf-8"))
        sc = _Scanner(rel, only)
        sc.visit(tree)
        hits.extend(sc.hits)
    return hits


def _unwaived(hits: list[Hit]) -> Iterator[Hit]:
    for h in hits:
        if (h.file, h.qualname) in ALLOWLIST:
            # A waiver covers non-amount uses only.
            if h.kind == "float-call" and FLOAT_AMOUNT_WORDS.search(h.text) or h.kind == "or-zero":
                yield h
            continue
        yield h


def test_in_scope_files_exist_and_parse():
    for rel in SCOPE:
        assert (ROOT / rel).is_file(), rel
        ast.parse((ROOT / rel).read_text(encoding="utf-8"))


def test_scoped_function_exists_in_loop():
    # the loop.py scope entry must still name a real function
    tree = ast.parse((ROOT / "src/subagent/loop/loop.py").read_text(encoding="utf-8"))
    names = {n.name for n in ast.walk(tree) if isinstance(n, ast.FunctionDef)}
    assert "_cost_sum" in names


def test_amounts_module_exists_for_the_scan():
    assert (ROOT / "src/subagent/amounts.py").is_file()


def test_no_unwaived_float_call_num_def_or_or_zero():
    bad = [f"{h.file}:{h.line} {h.qualname} [{h.kind}] {h.text}" for h in _unwaived(_scan())]
    assert not bad, "read amounts through subagent.amounts:\n" + "\n".join(bad)


def test_every_allowlist_entry_still_matches_something():
    matched = {(h.file, h.qualname) for h in _scan()}
    stale = [k for k in ALLOWLIST if k not in matched]
    assert not stale, f"stale allowlist entries: {stale}"


# The exact hit texts the whole-function waiver of config.load_paths covers (the 12 lines the waiver covered in
# config.load at 08a1a42). load_paths also holds the path-merge loop inlined from read_config: a new float()
# there, or anywhere else in the function, is not in this set and fails.
LOAD_PATHS_WAIVED = frozenset({
    "defaults['idle_timeout']", "defaults['run_timeout']",
    "_num(guard, 'supervisor_timeout', 120.0)", "_num(core, 'verify_timeout', 300.0)",
    "_num(core, 'chars_per_token', 3.5)", "_num(core, 'rate_limit_backoff', 5.0)",
    "_num(core, 'stream_cut_backoff', 5.0, positive=false)", "_num(core, 'throttle_backoff', 60.0)",
    "_num(telemetry, 'sample_seconds', 10.0)", "_num(core, 'balance_close_hours', 6.0)",
    "_num(core, 'throttle_close_minutes', 15.0)", "_num(core, 'lane_status_ttl_seconds', 1800.0, positive=false)",
})


def _waived_texts(hits: list[Hit], qualname: str = "load_paths") -> set[str]:
    scoped = [h for h in hits if (h.file, h.qualname) == ("src/subagent/config.py", qualname)]
    return {h.text for h in scoped} - {h.text for h in _unwaived(scoped)}


def test_load_paths_waiver_covers_exactly_the_twelve_lines():
    assert _waived_texts(_scan()) == LOAD_PATHS_WAIVED


def test_an_extra_float_call_in_load_paths_breaks_the_exact_set():
    extra = Hit("src/subagent/config.py", "load_paths", "float-call", 1, "x")
    assert _waived_texts([*(h for h in _scan()), extra]) != LOAD_PATHS_WAIVED


def test_allowlist_never_names_an_amount_read():
    # every entry carries a reason and names none of the amount-reading functions
    for (rel, qual), reason in ALLOWLIST.items():
        assert reason.strip()
        assert rel in SCOPE
        leaf = qual.split(".")[-1].lower()
        assert not re.search(r"cost|credit|price|pricing|usd|token|amount|cash", leaf), qual


def test_pending_exceptions_are_exactly_the_four():
    assert set(PENDING_EXCEPTIONS) == {"runs.py", "providers/", "lane_status.py", "graph/"}
    for name in PENDING_EXCEPTIONS:
        assert (ROOT / "src/subagent" / name.rstrip("/")).exists(), name
    scanned = {Path(rel).name for rel in SCOPE}
    assert not scanned & {n.rstrip("/") for n in PENDING_EXCEPTIONS}


def test_scanner_detects_each_pattern():
    # self-check of the scan (so the scan itself cannot rot into a no-op)
    src = (
        "def _num(v):\n    return float(v)\n"
        "def f(u):\n    return u.get('input') or 0\n"
        "def g(x):\n    return float(x['cost'])\n"
        "def _to_float(v):\n    return read_amount(v)\n"
        "def h(r):\n    return r['ts'] or 0.0\n"
    )
    sc = _Scanner("x.py", None)
    sc.visit(ast.parse(src))
    kinds = sorted((h.qualname, h.kind) for h in sc.hits)
    assert kinds == [
        ("_num", "float-call"), ("_num", "num-def"),
        ("f", "or-zero"), ("g", "float-call"),
    ]
