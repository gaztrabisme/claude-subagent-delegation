"""G1u spec 4a: no `round(` over an amount outside `amounts.py` unless it wraps an `amounts` helper.

A per-line allowlist (file, function, a substring naming one line) with reasons, a stale-entry
check, and scanner self-tests on snippets. The scan flags the line, never the function.
"""

from __future__ import annotations

import pytest

from .round_scanner import FILES, HELPERS, ROOT, Hit, scan_all, scan_file, scan_source

# (file, function qualname, a substring of the flagged source line) -> reason.
# Seeded ONLY with uses that are not amounts. An amount (cost, credits, tokens, a price) must
# never be added here: read it through subagent.amounts and round the result.
# Empty today: every `round(` over an amount word in the scanned files is a real amount
# (loop.py credits, and bench/run.py worker_credits and worker_usd, whose argument is a plain
# name rather than an `amounts` helper call), and `round(a / b, 3)` pass rates and
# `round(time.time() - started)` carry no amount word, so the scan does not flag them.
ALLOWLIST: dict[tuple[str, str, str], str] = {}


def _waived(hit: Hit, allowlist=None) -> bool:
    allowlist = ALLOWLIST if allowlist is None else allowlist
    return any(
        (hit.file, hit.qualname) == (rel, qual) and sub in hit.source
        for (rel, qual, sub) in allowlist
    )


def unwaived(hits: list[Hit], allowlist=None) -> list[Hit]:
    return [h for h in hits if not _waived(h, allowlist)]


def stale(allowlist, hits: list[Hit]) -> list[tuple[str, str, str]]:
    return [
        key for key in allowlist
        if not any((h.file, h.qualname) == key[:2] and key[2] in h.source for h in hits)
    ]


def _fmt(h: Hit) -> str:
    return f"{h.file}:{h.line} {h.qualname} [{h.kind}] {h.source}"


# ---- the scan on the real files ---------------------------------------------------


def test_scanned_files_exist_and_parse():
    for rel in FILES:
        assert (ROOT / rel).is_file(), rel
        scan_file(rel)


def test_no_unwaived_round_over_an_amount_outside_amounts():
    bad = [_fmt(h) for h in unwaived(scan_all())]
    assert not bad, (
        "round an amount only after reading it through subagent.amounts "
        "(round(read_amount(v), 2), round(checked_sum(parts), 2)):\n" + "\n".join(bad)
    )


def test_every_allowlist_entry_still_matches_a_flagged_line():
    assert not stale(ALLOWLIST, scan_all()), "stale allowlist entries"


def test_every_allowlist_entry_names_one_line_with_a_reason():
    for (rel, qual, sub), reason in ALLOWLIST.items():
        assert reason.strip(), (rel, qual)
        assert rel in FILES, rel
        assert qual.strip() and sub.strip()
        assert "round(" in sub and len(sub.strip()) >= 12, f"{sub!r} must name one round( line"
        lines = [ln for ln in (ROOT / rel).read_text(encoding="utf-8").splitlines() if sub in ln]
        assert len(lines) == 1, f"{sub!r} must name exactly one source line, found {len(lines)}"


def test_the_allowlist_holds_no_amount_reader():
    amount = ("cost", "usd", "credit", "token", "price", "cash", "saving", "monthly")
    for (_rel, qual, sub), reason in ALLOWLIST.items():
        assert not any(w in sub.lower() for w in amount), (qual, sub)
        assert "amount" not in reason.lower() or "not an amount" in reason.lower(), reason


def test_amounts_module_is_not_in_the_scanned_files():
    assert "src/subagent/amounts.py" not in FILES


# ---- the allowlist mechanics ------------------------------------------------------


def _hit(src="x = round(credits, 2)", qual="f", file="src/a.py") -> Hit:
    return Hit(file, qual, "round-call", 3, src, "round(credits, 2)")


def test_a_waiver_covers_one_line_not_the_function():
    waived = _hit("rate = round(price_ratio, 3)")
    other = _hit("x = round(credits, 2)")
    allowlist = {("src/a.py", "f", "rate = round(price_ratio, 3)"): "a ratio, not an amount"}
    assert unwaived([waived, other], allowlist) == [other]


def test_a_waiver_does_not_cross_functions_or_files():
    allowlist = {("src/a.py", "f", "x = round(credits, 2)"): "reason"}
    assert unwaived([_hit(qual="g")], allowlist)
    assert unwaived([_hit(file="src/b.py")], allowlist)
    assert not unwaived([_hit()], allowlist)


def test_a_stale_entry_is_reported():
    allowlist = {
        ("src/a.py", "f", "x = round(credits, 2)"): "still there",
        ("src/a.py", "f", "gone = round(usd, 4)"): "the line was fixed",
        ("src/a.py", "old_name", "x = round(credits, 2)"): "function renamed",
    }
    assert stale(allowlist, [_hit()]) == [
        ("src/a.py", "f", "gone = round(usd, 4)"),
        ("src/a.py", "old_name", "x = round(credits, 2)"),
    ]


def test_an_empty_allowlist_is_never_stale():
    assert stale({}, [_hit()]) == []


# ---- the scanner itself -----------------------------------------------------------

FLAGGED = [
    "def f(credits):\n    return round(credits, 2)\n",
    "def f(run):\n    return round(run.usage.credits, 2)\n",
    "def f(total_cost):\n    return round(total_cost, 4)\n",
    "def f(r):\n    return round(r['usd'], 4)\n",
    "def f(r):\n    return round(r.get('input_tokens'), 1)\n",
    "def f(price):\n    return round(price)\n",
    "def f(credits):\n    return round(float(credits), 2)\n",
    "def f(credits):\n    return round(number=credits, ndigits=2)\n",
    "def f(a, credits):\n    return round(checked_sum(a) + credits, 2)\n",
    "def f(a, credits):\n    return round(wrapper(credits), 2)\n",
    "def f(credits):\n    return round(read_amount_like(credits), 2)\n",
    "def f(credits):\n    return round(other.read_amount(credits), 2)\n",
    "def f(credits):\n    return round(credits, 2) if credits else None\n",
    "def f(v):\n    return [round(x['output'], 2) for x in v]\n",
]


@pytest.mark.parametrize("src", FLAGGED, ids=lambda s: s.splitlines()[1].strip())
def test_scanner_flags_round_over_an_amount_word(src):
    hits = scan_source(src, "snippet.py")
    assert [(h.kind, h.qualname) for h in hits] == [("round-call", "f")], hits


@pytest.mark.parametrize("word", [
    "cost", "credit", "credits", "token", "tokens", "usd", "price", "pricing", "cash", "amount",
    "monthly", "saving", "input", "output", "cache", "usage",
])
def test_scanner_knows_each_amount_word(word):
    assert scan_source(f"def f(r):\n    return round(r['{word}'], 2)\n"), word


CLEAN = [
    "def f(started):\n    return round(time.time() - started)\n",
    "def f(a, b):\n    return round(a / b, 3)\n",
    "def f(builder):\n    return round(builder['verified_passed'] / builder['runs'], 3)\n",
    "def f(v):\n    return round(read_amount(v), 2)\n",
    "def f(v):\n    return round(amounts.read_amount(v), 2)\n",
    "def f(v):\n    return round(subagent.amounts.read_amount(v), 2)\n",
    "def f(parts):\n    return round(checked_sum(parts), 2)\n",
    "def f(parts):\n    return round(checked_sum(p['credits'] for p in parts), 2)\n",
    "def f(m):\n    return round(read_part(m, 'input'), 2)\n",
    "def f(a, b):\n    return round(signed_difference(a, b), 2)\n",
    "def f(parts):\n    return round(checked_signed_sum(parts), 2)\n",
    "def f(parts):\n    return round(amounts.checked_sum(parts), 4)\n",
    "def f(x):\n    return my_round(x['credits'], 2)\n",
    "def f(x):\n    return x.round(x['credits'])\n",
    "def f(x):\n    return rounded(x['credits'])\n",
    "def f(x):\n    return len(x['credits'])\n",
]


@pytest.mark.parametrize("src", CLEAN, ids=lambda s: s.splitlines()[1].strip())
def test_scanner_ignores_other_calls_and_helper_wrapped_rounds(src):
    assert scan_source(src, "snippet.py") == []


def test_every_amounts_helper_is_exempt():
    assert {"read_amount", "checked_sum", "read_part", "signed_difference",
                       "checked_signed_sum"} == HELPERS
    from subagent import amounts
    for name in HELPERS:
        assert callable(getattr(amounts, name)), name


def test_scanner_skips_amounts_py_itself():
    src = "def f(credits):\n    return round(credits, 2)\n"
    assert scan_source(src, "src/subagent/amounts.py") == []
    assert scan_source(src, "src/subagent/other.py")


def test_scanner_reports_the_line_the_source_and_the_enclosing_scope():
    src = (
        "class K:\n"
        "    def m(self, run):\n"
        "        ok = 1\n"
        "        return round(run.usage.credits, 2)\n"
        "def top(c):\n"
        "    def inner():\n"
        "        return round(c['usd'], 4)\n"
        "    return inner\n"
        "z = round(cost, 1)\n"
    )
    hits = scan_source(src, "m.py")
    assert [(h.qualname, h.line) for h in hits] == [("K.m", 4), ("top.inner", 7), ("<module>", 9)]
    assert hits[0].source == "return round(run.usage.credits, 2)"
    assert hits[0].file == "m.py"


def test_scanner_flags_each_round_on_a_line_separately():
    src = "def f(a, b):\n    return round(a['usd'], 2) + round(b['credits'], 2)\n"
    assert len(scan_source(src)) == 2


def test_scanner_looks_inside_a_helper_wrapped_round_only_for_the_first_argument():
    # the helper must be the argument itself; a nested round over an amount is still flagged
    src = "def f(c):\n    return round(checked_sum([round(c['usd'], 2)]), 2)\n"
    assert [h.text for h in scan_source(src)] == ["round(c['usd'], 2)"]
