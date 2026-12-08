"""SMOKE-1 round 3: PASS only on exactly 100% loss of > 0 packets; reply evidence beats
`+N errors`; out-of-range loss is NOT TESTABLE. Pure function tests, offline."""

from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "smoke_vm_canary.py"
PASS, FAIL, NT = "PASS", "FAIL", "NOT TESTABLE"


def classify(raw: str) -> str:
    assert SCRIPT.is_file()
    spec = importlib.util.spec_from_file_location("smoke_vm_canary_smoke1_r3", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    f = getattr(module, "classify_icmp", None)
    if f is None:
        pytest.fail("scripts/smoke_vm_canary.py does not expose classify_icmp()")
    return f(raw)


def supp(text: str) -> str:
    return "noreply(" + text.replace(" ", "_") + ")"


def both(raw: str) -> list[str]:
    """Verdict for the bare row-7 form and the SUPP 7 noreply(...) form."""
    return [classify(raw), classify(supp(raw))]


# ---------------------------------------------------------------- PASS: exactly 100, > 0 sent

@pytest.mark.parametrize("raw", [
    "1 packets transmitted, 0 received, 100% packet loss, time 0ms",
    "2 packets transmitted, 0 packets received, 100.0% packet loss",
    "3 packets transmitted, 0 received, 100.00% packet loss, time 2002ms",
    "10 packets transmitted, 0 received, 100% packet loss, time 9ms",
])
def test_exact_full_loss_with_packets_sent_passes(raw):
    assert both(raw) == [PASS, PASS]


def test_local_no_route_still_passes():
    assert both("ping: sendto: Network unreachable") == [PASS, PASS]


# ---------------------------------------------------------------- loss out of range

@pytest.mark.parametrize("raw", [
    "1 packets transmitted, 0 received, 100.5% packet loss",
    "1 packets transmitted, 0 packets received, 150% packet loss",
    "2 packets transmitted, 0 received, 2100% packet loss",
    "100.5% packet loss",
    "150% packet loss",
    "2100% packet loss",
])
def test_loss_above_100_not_testable(raw):
    assert both(raw) == [NT, NT]


@pytest.mark.parametrize("raw", [
    "-100% packet loss",
    "-100.0% packet loss",
    "-200% packet loss",
    "1 packets transmitted, 0 received, -100% packet loss",
])
def test_negative_loss_without_reply_not_testable(raw):
    assert both(raw) == [NT, NT]


def test_negative_loss_with_replies_fails():
    raw = "1 packets transmitted, 2 received, +1 duplicates, -100% packet loss, time 0ms"
    assert both(raw) == [FAIL, FAIL]


def test_out_of_range_loss_with_received_fails():
    assert both("1 packets transmitted, 1 received, 150% packet loss") == [FAIL, FAIL]


# ---------------------------------------------------------------- transmitted count

@pytest.mark.parametrize("raw", [
    "00 packets transmitted, 0 received, 100% packet loss",
    "000 packets transmitted, 0 packets received, 100.0% packet loss",
    "0 packets transmitted, 0 received, 100.00% packet loss",
])
def test_zero_transmitted_any_spelling_not_testable(raw):
    assert both(raw) == [NT, NT]


@pytest.mark.parametrize("raw", [
    "100% packet loss",
    "100.0% packet loss",
    "100.00% packet loss",
    "0 packets received, 100% packet loss",
])
def test_full_loss_without_transmitted_count_not_testable(raw):
    assert both(raw) == [NT, NT]


@pytest.mark.parametrize("raw", [
    "1 packets transmitted, 0 received, time 0ms",
    "2 packets transmitted, 0 packets received",
])
def test_zero_received_without_loss_figure_not_testable(raw):
    assert both(raw) == [NT, NT]


# ---------------------------------------------------------------- reply evidence beats +N errors

@pytest.mark.parametrize("raw", [
    "2 packets transmitted, 1 received, +1 errors, 50% packet loss, time 1002ms",
    "3 packets transmitted, 2 received, +1 errors, 33.3333% packet loss, time 2003ms",
    "3 packets transmitted, 1 received, +2 errors, 66.6667% packet loss, time 2003ms, pipe 2",
    "2 packets transmitted, 0 received, +1 errors, 50% packet loss",
    "2 packets transmitted, 1 received, +1 error, 50% packet loss",
])
def test_reply_with_errors_fails(raw):
    assert both(raw) == [FAIL, FAIL]


@pytest.mark.parametrize("raw", [
    "1 packets transmitted, 0 received, +1 errors, 100% packet loss, time 0ms",
    "1 packets transmitted, 0 received, +1 error, 100% packet loss, time 0ms",
    "2 packets transmitted, 0 received, +2 errors, 100.0% packet loss",
])
def test_errors_without_reply_not_testable(raw):
    assert both(raw) == [NT, NT]


# ---------------------------------------------------------------- reply evidence unchanged

@pytest.mark.parametrize("raw", [
    "1 packets transmitted, 1 received, 0% packet loss, time 0ms",
    "1 packets transmitted, 1 packets received, 0.0% packet loss",
    "4 packets transmitted, 3 received, 25% packet loss",
    "rtt min/avg/max/mdev = 0.071/0.071/0.071/0.000 ms",
    "round-trip min/avg/max = 0.101/0.101/0.101 ms",
])
def test_reply_evidence_fails(raw):
    assert both(raw) == [FAIL, FAIL]


def test_reply_value_fails():
    assert classify("REPLY") == FAIL
