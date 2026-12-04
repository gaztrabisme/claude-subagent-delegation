"""G1t round 2 section 4: a stronger, per-line scan of the cost pipeline.

The G1t scan (tests/g1t/test_scan.py) stays. This one adds `int(` calls, `.get(key, 0)`, and
bare `sum(` over anything named like an amount, scans all of loop.py and scripts/coord_meter.py,
and waives a line, never a function.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from .scanner import FILES, ROOT, Hit, scan_all, scan_file, scan_source

# (file, function qualname, a substring of the flagged source line) -> reason.
# Seeded ONLY with uses that are not amounts. A cost, credit, token count from a trace or a
# price must never be added here: fix the read instead.
ALLOWLIST: dict[tuple[str, str, str], str] = {
    ("src/subagent/config.py", "Settings.result_cap_chars",
     "int(self.summary_tokens * self.chars_per_token)"):
        "characters allowed for a summary: a configuration knob (a count times a ratio), "
        "not a cost, credit or token amount read from a trace or a price",
    ("src/subagent/config.py", "load_paths", "summary_tokens=int(_int(core, \"summary_tokens\", 2000))"):
        "the summary-length knob of [core], already read by the config's typed integer getter; "
        "a setting, not an amount",
    ("src/subagent/config.py", "load_paths", "chars_per_token=float(_num(core, \"chars_per_token\", 3.5))"):
        "the characters-per-token ratio of [core], read by the config's typed knob getter; "
        "a setting, not an amount",
}

# Modules outside this package, listed so a new module cannot slip in unseen. Not scanned.
PENDING_EXCEPTIONS: dict[str, str] = {
    "runs.py": "M-R's open security branches change it",
    "providers/": "M-R's open security branches change it",
    "lane_status.py": "M-R's open security branches change it",
    "graph/": "M-D's track",
    "scripts/graph_scale_gate/": "M-D's track, with graph/",
}


def _waived(hit: Hit, allowlist=ALLOWLIST) -> bool:
    return any(
        (hit.file, hit.qualname) == (rel, qual) and sub in hit.source
        for (rel, qual, sub) in allowlist
    )


def unwaived(hits: list[Hit], allowlist=ALLOWLIST) -> list[Hit]:
    return [h for h in hits if not _waived(h, allowlist)]


def _fmt(h: Hit) -> str:
    return f"{h.file}:{h.line} {h.qualname} [{h.kind}] {h.source}"


# ---- the scan on the real files ---------------------------------------------------


def test_scanned_files_exist_and_parse():
    for rel in FILES:
        assert (ROOT / rel).is_file(), rel
        scan_file(rel)


def test_scan_covers_all_of_loop_and_coord_meter():
    assert "src/subagent/loop/loop.py" in FILES
    assert "scripts/coord_meter.py" in FILES
    for rel in (
        "src/subagent/report.py", "src/subagent/telemetry/cost.py", "bench/run.py",
        "src/subagent/config.py",
    ):
        assert rel in FILES


def test_no_unwaived_amount_read_outside_amounts():
    bad = [_fmt(h) for h in unwaived(scan_all())]
    assert not bad, (
        "read amounts through subagent.amounts (read_amount, checked_sum, checked_signed_sum, "
        "read_part):\n" + "\n".join(bad)
    )


def test_every_allowlist_entry_still_matches_a_flagged_line():
    hits = scan_all()
    stale = [
        key for key in ALLOWLIST
        if not any((h.file, h.qualname) == key[:2] and key[2] in h.source for h in hits)
    ]
    assert not stale, f"stale allowlist entries: {stale}"


def test_every_allowlist_entry_is_one_line_with_a_reason():
    for (rel, qual, sub), reason in ALLOWLIST.items():
        assert reason.strip(), (rel, qual)
        assert rel in FILES, rel
        assert qual.strip() and sub.strip()
        assert len(sub.strip()) >= 12, f"{sub!r} is too short to name one line"
        lines = [ln for ln in (ROOT / rel).read_text(encoding="utf-8").splitlines() if sub in ln]
        assert len(lines) == 1, f"{sub!r} must name exactly one source line, found {len(lines)}"


def test_allowlist_names_no_amount_reader():
    import re

    amount = re.compile(r"cost|credit|price|pricing|usd|cash|saving|monthly|amount", re.IGNORECASE)
    for (_rel, qual, sub) in ALLOWLIST:
        assert not amount.search(qual.split(".")[-1]), qual
        assert "cost" not in sub.lower() and "usd" not in sub.lower() and "credit" not in sub.lower()


def test_a_waiver_covers_one_line_not_the_function():
    # config.load_paths holds two waived lines; a third flagged line in the same function is not waived
    hits = [h for h in scan_all() if (h.file, h.qualname) == ("src/subagent/config.py", "load_paths")]
    other = Hit("src/subagent/config.py", "load_paths", "int-call", 1, "usd = int(cost_value)", "int(cost_value)")
    assert len(hits) == 2  # summary_tokens and chars_per_token; an empty list must not pass
    assert all(_waived(h) for h in hits)
    assert not _waived(other)


# ---- pending list -----------------------------------------------------------------


def test_pending_exceptions_are_exactly_the_four_plus_the_graph_scale_gate():
    assert set(PENDING_EXCEPTIONS) == {
        "runs.py", "providers/", "lane_status.py", "graph/", "scripts/graph_scale_gate/",
    }
    for name, reason in PENDING_EXCEPTIONS.items():
        assert reason.strip()
        base = ROOT if name.startswith("scripts/") else ROOT / "src" / "subagent"
        assert (base / name.rstrip("/")).exists(), name


def test_no_scanned_file_is_a_pending_exception():
    for rel in FILES:
        for name in PENDING_EXCEPTIONS:
            prefix = name if name.startswith("scripts/") else f"src/subagent/{name}"
            assert not rel.startswith(prefix), (rel, name)


# ---- the scanner itself: each pattern is caught -----------------------------------

CASES: list[tuple[str, str, str]] = [
    ("float-call", "def f(r):\n    return float(r['cost_usd'])\n", "f"),
    ("float-call", "def f(u):\n    return float(u.get('credits'))\n", "f"),
    ("int-call", "def f(u):\n    return int(u['input_tokens'])\n", "f"),
    ("int-call", "def f(tokens):\n    return int(tokens)\n", "f"),
    ("int-call", "def f(v):\n    return int(v.get('cache_read'))\n", "f"),
    ("get-zero", "def f(u):\n    return u.get('input_tokens', 0)\n", "f"),
    ("get-zero", "def f(u):\n    return u.get('credits', 0.0)\n", "f"),
    ("get-zero", "def f(u):\n    return u.get('saving_usd', 0)\n", "f"),
    ("or-zero", "def f(u):\n    return u['output'] or 0\n", "f"),
    ("or-zero", "def f(run):\n    return run.usage.credits or 0.0\n", "f"),
    ("or-zero", "def f(r):\n    return r.get('cash_usd') or 0\n", "f"),
    ("bare-sum", "def f(rows):\n    return sum(r['input'] for r in rows)\n", "f"),
    ("bare-sum", "def f(credits):\n    return sum(credits)\n", "f"),
    ("bare-sum", "def f(rows):\n    return sum([r['monthly_usd'] for r in rows])\n", "f"),
]


@pytest.mark.parametrize(("kind", "src", "qual"), CASES, ids=[f"{k}-{i}" for i, (k, _, _) in enumerate(CASES)])
def test_scanner_catches_each_pattern(kind, src, qual):
    hits = scan_source(src, "snippet.py")
    assert [(h.kind, h.qualname) for h in hits if h.kind == kind] == [(kind, qual)], hits


@pytest.mark.parametrize("word", [
    "cost", "credit", "credits", "token", "tokens", "usd", "price", "pricing", "cash", "amount",
    "monthly", "saving", "input", "output", "cache", "usage",
])
def test_scanner_knows_each_amount_word(word):
    assert scan_source(f"def f(r):\n    return float(r['{word}'])\n"), word
    assert scan_source(f"def f(r):\n    return r.get('{word}', 0)\n"), word
    assert scan_source(f"def f(r):\n    return r['{word}'] or 0\n"), word
    assert scan_source(f"def f(r):\n    return sum(r['{word}'] for r in r)\n"), word


@pytest.mark.parametrize("src", [
    "def f(r):\n    return float(r['ts'])\n",
    "def f(r):\n    return int(r['wall_seconds'])\n",
    "def f(r):\n    return r.get('name', 0)\n",
    "def f(r):\n    return r.get('input_tokens', 1)\n",
    "def f(r):\n    return r.get('input_tokens')\n",
    "def f(r):\n    return r['elapsed'] or 0\n",
    "def f(r):\n    return r['input'] or 1\n",
    "def f(r):\n    return sum(1 for x in r if x)\n",
    "def f(r):\n    return sum(len(x) for x in r)\n",
    "def f(r):\n    return len(r['input'])\n",
], ids=lambda s: s.splitlines()[1].strip())
def test_scanner_ignores_non_amount_lines(src):
    assert scan_source(src) == []


def test_scanner_reports_the_line_and_the_enclosing_function():
    src = (
        "class K:\n"
        "    def m(self, u):\n"
        "        ok = 1\n"
        "        return int(u['input'])\n"
        "def top(u):\n"
        "    def inner():\n"
        "        return sum(u['cost'])\n"
        "    return inner\n"
    )
    hits = scan_source(src, "snippet.py")
    assert [(h.qualname, h.line, h.source) for h in hits] == [
        ("K.m", 4, "return int(u['input'])"),
        ("top.inner", 7, "return sum(u['cost'])"),
    ]


def test_waiver_logic_waives_one_line_and_leaves_its_neighbour():
    src = (
        "def f(u, v):\n"
        "    a = int(u['input_tokens'])  # the waived one\n"
        "    b = int(v['output_tokens'])\n"
        "    return a + b\n"
    )
    hits = scan_source(src, "snippet.py")
    allow = {("snippet.py", "f", "a = int(u['input_tokens'])"): "test"}
    left = unwaived(hits, allow)
    assert [h.source for h in left] == ["b = int(v['output_tokens'])"]
    assert unwaived(hits, {("snippet.py", "g", "a = int(u['input_tokens'])"): "wrong function"}) == hits
    assert unwaived(hits, {}) == hits


def test_scanner_is_not_pointed_at_amounts_py():
    assert "src/subagent/amounts.py" not in FILES
    assert Path(ROOT / "src/subagent/amounts.py").is_file()
