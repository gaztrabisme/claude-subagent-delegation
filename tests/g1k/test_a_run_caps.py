"""G1k section A (items 1, 2): `refused_codes` edge shapes in the run caps.

Offline; same fixtures as G1i. A run record leaves the caps only when it is an
envelope + no_lane refusal AND `refused_codes` is absent (S123) or all "envelope".
"""

from __future__ import annotations

import pytest

from ..g1h.test_envelope_refusals_not_counted import record, write_trace
from ..g1h_fix.test_fallback_runs_counted import counts


def _refused(codes):
    return record(0, lane="glm", state="failed", refusal_code="envelope",
                  finish_reason="no_lane", turns=0, refused_codes=codes)


def test_null_code_in_refused_codes_counts(tmp_path):
    # guard (item 1): passes on the current code as well
    write_trace(tmp_path, [_refused([None, "envelope"])])
    assert counts(tmp_path, "glm") == (1, 1)


def test_only_null_code_counts(tmp_path):
    # guard (item 1): passes on the current code as well
    write_trace(tmp_path, [_refused([None])])
    assert counts(tmp_path, "glm") == (1, 1)


@pytest.mark.parametrize("bad", [None, "envelope", "", 7, {"0": "envelope"}])
def test_non_list_refused_codes_counts(tmp_path, bad):
    write_trace(tmp_path, [_refused(bad)])
    assert counts(tmp_path, "glm") == (1, 1)


def test_missing_refused_codes_key_keeps_s123(tmp_path):
    # guard (item 2): passes on the current code as well
    write_trace(tmp_path, [record(0, lane="glm", state="failed", refusal_code="envelope",
                                  finish_reason="no_lane", turns=0)])
    assert counts(tmp_path, "glm") == (0, 0)


def test_mixed_shapes_exact_counts(tmp_path):
    write_trace(tmp_path, [
        _refused(["envelope"]),                       # not counted
        record(1, lane="glm", state="failed", refusal_code="envelope",
               finish_reason="no_lane", turns=0),     # legacy: not counted
        record(2, lane="glm", state="failed", refusal_code="envelope",
               finish_reason="no_lane", turns=0, refused_codes=None),   # counted
        record(3, lane="glm", state="failed", refusal_code="envelope",
               finish_reason="no_lane", turns=0, refused_codes="envelope"),  # counted
        record(4, lane="glm", state="failed", refusal_code="envelope",
               finish_reason="no_lane", turns=0, refused_codes=[None]),  # counted
    ])
    assert counts(tmp_path, "glm") == (3, 3)
