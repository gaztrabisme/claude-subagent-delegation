"""S0 step 2a review r1 (NemoChonk run-361a9faaebc3): two class rules.

1. A tooling marker counts only when the output shows no test ran. Output with test
   results (a pytest summary such as "1 failed" / "3 passed", or a line starting with
   "FAILED " or "ERROR ") is an ordinary test result, whatever text it quotes.
   "No such file or directory" is not a marker (tests raise FileNotFoundError).
2. The program is recognised by its basename: `/usr/bin/python3 -m pytest`,
   `.venv/bin/pytest`, `python3.11 -m pytest` all run pytest.
"""
from __future__ import annotations

import pytest

from subagent import statuses
from subagent.statuses import EndStatus, classify


def _c(**kw):
    base = {"state": "completed_unverified", "finish_reason": "completed",
            "verification_passed": False, "verification_exit_code": 1, "changed_files": 1}
    base.update(kw)
    return classify(**base)


def test_no_such_file_is_not_a_marker():
    assert "No such file or directory" not in statuses.TOOLING_MARKERS


@pytest.mark.parametrize("out", [
    "FAILED tests/test_x.py::test_a - FileNotFoundError: No such file or directory",
    "E   AssertionError: 'command not found' != ''\n1 failed, 3 passed in 0.2s",
    "ERROR tests/test_y.py - sh: foo: command not found",
])
def test_marker_inside_test_results_is_an_oracle_rejection(out):
    assert _c(verification_command="pytest -q", verification_output=out) \
        is EndStatus.REJECTED_ORACLE


def test_marker_with_no_test_results_is_still_misconfigured():
    assert _c(verification_output="sh: 1: pytest: command not found") \
        is EndStatus.VERIFY_MISCONFIGURED


@pytest.mark.parametrize("cmd", ["/usr/bin/python3 -m pytest", ".venv/bin/pytest -q",
                                 "python3.11 -m pytest tests", "uv run /x/bin/pytest"])
def test_pytest_by_basename(cmd):
    assert _c(verification_exit_code=5, verification_command=cmd) \
        is EndStatus.VERIFY_MISCONFIGURED


@pytest.mark.parametrize("cmd", ["./pytest_wrapper.sh", "python3 -m mypkg", "mypytest"])
def test_lookalikes_are_not_pytest(cmd):
    assert _c(verification_exit_code=5, verification_command=cmd) \
        is EndStatus.REJECTED_ORACLE
