"""G1t round 2 section 1: the contract of `signed_difference` and `checked_signed_sum`."""

from __future__ import annotations

import importlib
from decimal import Decimal

import pytest

NAN = float("nan")
INF = float("inf")


@pytest.fixture
def amounts():
    # imported per test so a missing name fails each test, not collection
    mod = importlib.import_module("subagent.amounts")
    for name in ("signed_difference", "checked_signed_sum"):
        assert hasattr(mod, name), f"subagent.amounts.{name} is missing"
    return mod


# ---- signed_difference ------------------------------------------------------------


@pytest.mark.parametrize(
    ("a", "b", "want"),
    [
        (5, 3, 2.0), (3, 5, -2.0), (0, 0, 0.0), (1.5, 0.25, 1.25), (0.25, 1.5, -1.25),
        (-1, -4, 3.0), (-2.5, 1, -3.5), (10**20, 1, 1e20 - 1.0), (1e308, 1e308, 0.0),
        (1e308, -1e308 / 2, 1.5e308),
    ],
)
def test_signed_difference_is_a_minus_b_as_float(amounts, a, b, want):
    out = amounts.signed_difference(a, b)
    assert isinstance(out, float)
    assert out == want


def test_signed_difference_keeps_a_negative_result(amounts):
    assert amounts.signed_difference(1.0, 4.5) == -3.5


@pytest.mark.parametrize(
    "bad",
    [None, True, False, NAN, INF, -INF, "1.5", "0", "null", "", [], {}, (1,), Decimal("1"),
     object(), 10**400, -(10**400)],
    ids=repr,
)
def test_signed_difference_a_rejected_operand_is_none_in_either_position(amounts, bad):
    assert amounts.signed_difference(bad, 1.0) is None
    assert amounts.signed_difference(1.0, bad) is None
    assert amounts.signed_difference(bad, bad) is None


@pytest.mark.parametrize("a, b", [(1e308, -1e308), (-1e308, 1e308), (1.7e308, -1.7e308)])
def test_signed_difference_an_overflowing_result_is_none_and_never_raises(amounts, a, b):
    assert amounts.signed_difference(a, b) is None


def test_signed_difference_never_raises_on_hostile_operands(amounts):
    class Exploding:
        def __float__(self):
            raise RuntimeError("boom")

        def __sub__(self, other):
            raise RuntimeError("boom")

        __rsub__ = __sub__

    assert amounts.signed_difference(Exploding(), 1.0) is None
    assert amounts.signed_difference(1.0, Exploding()) is None


# ---- checked_signed_sum -----------------------------------------------------------


@pytest.mark.parametrize(
    ("values", "want"),
    [
        ([], 0.0), ([1, 2, 3], 6.0), ([1, -2, 0.5], -0.5), ([-1.5], -1.5), ([-1, -2], -3.0),
        ([0.5, -0.5], 0.0), (["1.5", -0.5], 1.0), (["-1.5", 1], -0.5), ([" -2 ", "3"], 1.0),
        ([1e308, -1e308], 0.0), ([-5, 5, 10], 10.0),
    ],
    ids=repr,
)
def test_checked_signed_sum_adds_signed_values_as_float(amounts, values, want):
    out = amounts.checked_signed_sum(values)
    assert isinstance(out, float)
    assert out == want


def test_checked_signed_sum_accepts_any_iterable(amounts):
    assert amounts.checked_signed_sum(v for v in (1, -3)) == -2.0
    assert amounts.checked_signed_sum(iter([2, 2])) == 4.0
    assert amounts.checked_signed_sum((1, -1.5)) == -0.5


@pytest.mark.parametrize(
    "bad",
    [None, True, False, NAN, INF, -INF, "nan", "inf", "-inf", "abc", "null", "unknown", "",
     "  ", [], {}, (1,), Decimal("1"), object(), 10**400, -(10**400), "1e999", "-1e999"],
    ids=repr,
)
def test_checked_signed_sum_one_rejected_part_makes_it_none(amounts, bad):
    assert amounts.checked_signed_sum([1.0, bad, -2.0]) is None
    assert amounts.checked_signed_sum([bad]) is None
    assert amounts.checked_signed_sum([bad, 1.0]) is None


@pytest.mark.parametrize(
    "values", [[1e308, 1e308], [-1e308, -1e308], [1e308, 1e308, -1e308]], ids=repr
)
def test_checked_signed_sum_a_non_finite_total_is_none(amounts, values):
    # the running total counts too, as in checked_sum
    assert amounts.checked_signed_sum(values) is None


def test_checked_signed_sum_never_raises_on_hostile_input(amounts):
    class Exploding:
        def __float__(self):
            raise RuntimeError("boom")

        def __str__(self):
            raise RuntimeError("boom")

    def boom():
        yield 1.0
        raise RuntimeError("iterator failed")

    assert amounts.checked_signed_sum([Exploding()]) is None
    assert amounts.checked_signed_sum(boom()) is None


def test_guard_checked_sum_and_read_amount_still_reject_negatives():
    from subagent import amounts
    # the signed helpers are additions; the unsigned reader is unchanged (G1t)
    assert amounts.read_amount(-1) is None
    assert amounts.checked_sum([1, -2]) is None
    assert amounts.checked_sum([1, 2]) == 3.0
