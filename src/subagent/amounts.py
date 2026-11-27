"""One validated reader for cost, credit, token and price numbers.

No imports from the rest of the package. `read_amount` and `checked_sum` never raise.
"""

from __future__ import annotations

import math
from collections.abc import Iterable
from typing import Any

_UNKNOWN_WORDS = frozenset({"null", "unknown", ""})


def read_amount(v: Any) -> float | None:
    """A finite float that is 0 or more, or None (unknown)."""
    if v is None or isinstance(v, bool):
        return None
    if isinstance(v, str):
        text = v.strip()
        if text.lower() in _UNKNOWN_WORDS:
            return None
        try:
            f = float(text)
        except (ValueError, OverflowError):
            return None
    elif isinstance(v, (int, float)):
        try:
            f = float(v)
        except OverflowError:
            return None
    else:
        return None
    if not math.isfinite(f) or f < 0:
        return None
    return f + 0.0  # -0.0 -> 0.0


def checked_sum(values: Iterable[Any]) -> float | None:
    """The float sum, or None if any element is rejected or the total is not finite."""
    try:
        total = 0.0
        for v in values:
            f = read_amount(v)
            if f is None:
                return None
            total += f
            if not math.isfinite(total):
                return None
        return total
    except Exception:
        return None


def read_part(mapping: Any, *names: str) -> float | None:
    """One usage-style part: 0.0 when every name is absent or None (how usage is
    recorded), the first present value when it is accepted, None when it is rejected."""
    if not hasattr(mapping, "get"):
        return None if mapping else 0.0
    for name in names:
        value = mapping.get(name)
        if value is None:
            continue
        return read_amount(value)
    return 0.0


def _signed_float(v: Any) -> float | None:
    """A finite number (int or float, not bool), negatives allowed; else None."""
    if v is None or isinstance(v, bool) or not isinstance(v, (int, float)):
        return None
    try:
        f = float(v)
    except (OverflowError, ValueError):
        return None
    return f + 0.0 if math.isfinite(f) else None


def signed_difference(a: Any, b: Any) -> float | None:
    """a - b for finite non-bool numbers, or None when either is rejected or the result
    is not finite. Never raises."""
    try:
        x = _signed_float(a)
        y = _signed_float(b)
        if x is None or y is None:
            return None
        diff = x - y
        return diff if math.isfinite(diff) else None
    except Exception:
        return None


def checked_signed_sum(values: Iterable[Any]) -> float | None:
    """checked_sum that accepts negative finite values (savings). Strings are parsed as
    read_amount parses them. None on any rejected element or a non-finite running total."""
    try:
        total = 0.0
        for v in values:
            if isinstance(v, str):
                text = v.strip()
                if text.lower() in _UNKNOWN_WORDS:
                    return None
                try:
                    f = float(text)
                except (ValueError, OverflowError):
                    return None
                if not math.isfinite(f):
                    return None
            else:
                f = _signed_float(v)
                if f is None:
                    return None
            total += f
            if not math.isfinite(total):
                return None
        return total
    except Exception:
        return None
