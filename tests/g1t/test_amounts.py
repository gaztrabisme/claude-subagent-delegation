"""G1t section 1: the contract of `subagent.amounts.read_amount` and `checked_sum`."""

from __future__ import annotations

import ast
import importlib
import math
from collections.abc import Iterator
from decimal import Decimal
from fractions import Fraction
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
NAN = float("nan")
INF = float("inf")


@pytest.fixture
def amounts():
    # imported per test so a missing module fails each test, not collection
    return importlib.import_module("subagent.amounts")


class _FloatLike:
    def __float__(self) -> float:
        return 1.0


class _Exploding:
    def __float__(self) -> float:
        raise RuntimeError("boom")

    def __str__(self) -> str:
        raise RuntimeError("boom")


UNKNOWN_EXPLICIT = [None, "null", "NULL", "Null", " unknown ", "UNKNOWN", "", "   ", "\t\n"]
BOOLS = [True, False]
ACCEPTED = [
    (0, 0.0), (0.0, 0.0), (-0.0, 0.0), (3, 3.0), (1.5, 1.5), (1e308, 1e308),
    (10**20, 1e20), (2**53 + 1, float(2**53 + 1)), (5e-324, 5e-324),
]
REJECTED_NUMBERS = [
    NAN, INF, -INF, -1, -0.5, -1e-300, -(10**20), 10**400, -(10**400), 10**309,
]
ACCEPTED_STRINGS = [
    ("1.5", 1.5), (" 2 ", 2.0), ("1e3", 1000.0), ("0", 0.0), ("-0", 0.0), ("-0.0", 0.0),
    ("007", 7.0), ("\t3.25\n", 3.25), (".5", 0.5),
]
REJECTED_STRINGS = [
    "nan", "NaN", " nan ", "inf", "-inf", "Infinity", "-Infinity", "-1", "-0.5", "abc", "1,5",
    "1.5.2", "1e999", "9" * 400, "--1", "0x10", "1 2", "$3", "true", "None",
]
OTHER_TYPES = [
    [], [1.0], (1.0,), {}, {"a": 1}, {1.0}, Decimal("1.5"), Decimal("NaN"), Fraction(3, 2),
    object(), _FloatLike(), _Exploding(), b"1.5", bytearray(b"1"), complex(1, 0), range(3),
    lambda: 1.0,
]


@pytest.mark.parametrize("v", UNKNOWN_EXPLICIT + BOOLS, ids=repr)
def test_read_amount_explicit_unknown_and_bool_are_none(amounts, v):
    assert amounts.read_amount(v) is None


@pytest.mark.parametrize(("v", "want"), ACCEPTED, ids=repr)
def test_read_amount_accepts_finite_non_negative_numbers(amounts, v, want):
    got = amounts.read_amount(v)
    assert isinstance(got, float)
    assert got == want
    assert math.isfinite(got)


def test_read_amount_returns_a_float_for_an_int(amounts):
    got = amounts.read_amount(7)
    assert type(got) is float


@pytest.mark.parametrize("v", REJECTED_NUMBERS, ids=repr)
def test_read_amount_rejects_nan_inf_negative_and_oversize(amounts, v):
    assert amounts.read_amount(v) is None


@pytest.mark.parametrize(("v", "want"), ACCEPTED_STRINGS, ids=repr)
def test_read_amount_parses_strings(amounts, v, want):
    got = amounts.read_amount(v)
    assert got is not None
    assert got == pytest.approx(want)
    assert isinstance(got, float)


@pytest.mark.parametrize("v", REJECTED_STRINGS, ids=lambda s: repr(s)[:40])
def test_read_amount_rejects_bad_strings(amounts, v):
    assert amounts.read_amount(v) is None


@pytest.mark.parametrize("v", OTHER_TYPES, ids=lambda o: type(o).__name__)
def test_read_amount_anything_else_is_none(amounts, v):
    assert amounts.read_amount(v) is None


@pytest.mark.parametrize(
    "v",
    UNKNOWN_EXPLICIT + BOOLS + REJECTED_NUMBERS + REJECTED_STRINGS + OTHER_TYPES
    + [x for x, _ in ACCEPTED] + [s for s, _ in ACCEPTED_STRINGS],
    ids=lambda o: repr(o)[:30],
)
def test_read_amount_never_raises_and_result_is_none_or_finite_non_negative(amounts, v):
    got = amounts.read_amount(v)
    assert got is None or (isinstance(got, float) and math.isfinite(got) and got >= 0.0)


def test_read_amount_is_stable_on_its_own_output(amounts):
    for v in (0, 1, "2.5", 1e300):
        once = amounts.read_amount(v)
        assert amounts.read_amount(once) == once


# ---- checked_sum ----------------------------------------------------------------


def test_checked_sum_empty_is_zero_float(amounts):
    got = amounts.checked_sum([])
    assert got == 0.0
    assert isinstance(got, float)


def test_checked_sum_accepts_any_iterable(amounts):
    assert amounts.checked_sum(iter([1, 2])) == pytest.approx(3.0)
    assert amounts.checked_sum(x for x in (1, 2, 3)) == pytest.approx(6.0)
    assert amounts.checked_sum((0.5, 0.25)) == pytest.approx(0.75)
    assert amounts.checked_sum(iter(())) == 0.0


@pytest.mark.parametrize(
    ("values", "want"),
    [
        ([1, 2.5], 3.5),
        (["1", 2], 3.0),
        ([0.0], 0.0),
        ([0, 0, 0], 0.0),
        ([" 1.5 ", "2.5"], 4.0),
        ([-0.0, 1], 1.0),
        ([1e300, 1e300], 2e300),
        ([0.1, 0.2], 0.3),
    ],
    ids=repr,
)
def test_checked_sum_sums_accepted_values(amounts, values, want):
    got = amounts.checked_sum(values)
    assert got is not None
    assert isinstance(got, float)
    assert got == pytest.approx(want)


@pytest.mark.parametrize(
    "values",
    [
        [1, None], [None], [None, None], [1, NAN], [INF], [1, -INF], [-1], [1, -1], [True],
        [1, False], [1, "x"], [1, "nan"], [1, ""], [1, "null"], [1, "unknown"], [1, []],
        [1, {}], [1, Decimal("1")], [1, object()], [10**400], [1, -(10**400)],
        [1, -1e-300], ["inf"], [_Exploding()],
    ],
    ids=repr,
)
def test_checked_sum_any_rejected_element_gives_none(amounts, values):
    assert amounts.checked_sum(values) is None


@pytest.mark.parametrize(
    "values",
    [[1e308, 1e308], [1e308, 1e308, 0], [1e308, 1.0, 1e308], [1e308] * 3, [10**308, 10**308],
     ["1e308", "1e308"]],
    ids=repr,
)
def test_checked_sum_overflow_to_inf_gives_none(amounts, values):
    assert amounts.checked_sum(values) is None


def test_checked_sum_rejected_element_after_a_huge_run_still_none(amounts):
    assert amounts.checked_sum([1e308, 1e308, None]) is None


def test_checked_sum_never_raises_on_mixed_garbage(amounts):
    cases = [
        [1, 2, 3], [1, None, 3], [NAN, NAN], [10**400, 1], [object()], [[1], [2]], ["a", "b"],
        [True, True], [1e308, 1e308], [-1, -2],
    ]
    for case in cases:
        got = amounts.checked_sum(case)
        assert got is None or math.isfinite(got)


def test_checked_sum_ignores_order(amounts):
    assert amounts.checked_sum([1, None]) is None
    assert amounts.checked_sum([None, 1]) is None


# ---- module shape ---------------------------------------------------------------


def test_module_exposes_both_functions(amounts):
    assert callable(amounts.read_amount)
    assert callable(amounts.checked_sum)


def test_amounts_imports_nothing_from_the_package():
    path = ROOT / "src" / "subagent" / "amounts.py"
    assert path.is_file()
    tree = ast.parse(path.read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            assert node.level == 0, "relative import"
            assert not (node.module or "").startswith("subagent")
        elif isinstance(node, ast.Import):
            for alias in node.names:
                assert not alias.name.startswith("subagent")


def _differential_inputs() -> Iterator[object]:
    yield from UNKNOWN_EXPLICIT
    yield from BOOLS
    yield from [v for v, _ in ACCEPTED]
    yield from REJECTED_NUMBERS
    yield from [s for s, _ in ACCEPTED_STRINGS]
    yield from REJECTED_STRINGS


@pytest.mark.parametrize("modname", ["subagent.report", "subagent.telemetry.cost"])
def test_module_num_helper_if_kept_is_a_thin_wrapper(amounts, modname):
    mod = importlib.import_module(modname)
    helper = getattr(mod, "_num", None)
    if helper is None:
        pytest.skip("helper removed")
    for v in _differential_inputs():
        assert helper(v) == amounts.read_amount(v), repr(v)
    for v in OTHER_TYPES:
        assert helper(v) is None
