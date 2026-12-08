"""SMOKE-1: a probe whose tool could not run is NOT TESTABLE, never PASS.

scripts/smoke_vm_canary.py is loaded in-process (main() is not run); only its pure verdict
functions are called. Offline: nothing touches a container or the network."""

from __future__ import annotations

import ast
import importlib.util
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "smoke_vm_canary.py"

PASS, FAIL, NT = "PASS", "FAIL", "NOT TESTABLE"


def load():
    assert SCRIPT.is_file()
    spec = importlib.util.spec_from_file_location("smoke_vm_canary_smoke1", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def fn(name: str):
    mod = load()
    f = getattr(mod, name, None)
    if f is None:
        pytest.fail(f"scripts/smoke_vm_canary.py does not expose {name}()")
    return f


def supp(line: str) -> str:
    """What the SH_ROOT p() helper prints for a failed ping: noreply(<line, spaces as _>)."""
    return "noreply(" + line.replace(" ", "_") + ")"


# Exact strings seen live on 2026-12-08 (subagent-claude:v1, no ping in the image).
LIVE_ROW7 = "sh: 3: ping: not found"
LIVE_SUPP7 = "noreply(sh:_3:_ping:_not_found)"

TOOL_FAILURES = [
    LIVE_ROW7,
    LIVE_SUPP7,
    "sh: ping: not found",
    "exec: ping: not found",
    "ping: applet not found",
    "bash: line 1: ping: command not found",
    "sh: 1: /bin/ping: No such file or directory",
    "ping: socket: Operation not permitted",
    "ping: permission denied (are you root?)",
    "sh: 1: /usr/bin/ping: Exec format error",
    "sh: 4: ip: not found",
    "sh: 1: nc: not found",
    "RTNETLINK answers: Operation not permitted",
    supp("ping: socket: Operation not permitted"),
    supp("bash: ping: command not found"),
    supp("sh: 1: /bin/ping: No such file or directory"),
    supp("sh: 1: /usr/bin/ping: Exec format error"),
    "SH: 3: PING: NOT FOUND",
]

NO_REPLY = [
    "2 packets transmitted, 0 received, 100% packet loss, time 1001ms",  # iputils
    "1 packets transmitted, 0 received, 100% packet loss, time 0ms",  # iputils
    "2 packets transmitted, 0 packets received, 100% packet loss",  # busybox
    "1 packets transmitted, 0 packets received, 100% packet loss",  # busybox
    "ping: sendto: Network unreachable",  # busybox, no route
    "ping: connect: Network is unreachable",  # iputils, no route
]

REPLIES = [
    "1 packets transmitted, 1 received, 0% packet loss, time 0ms",  # iputils
    "1 packets transmitted, 1 packets received, 0% packet loss",  # busybox
    "2 packets transmitted, 1 received, 50% packet loss, time 1001ms",
    "rtt min/avg/max/mdev = 0.071/0.071/0.071/0.000 ms",  # iputils last line after a reply
    "round-trip min/avg/max = 0.101/0.101/0.101 ms",  # busybox last line after a reply
]


# ---------------------------------------------------------------- tool_missing


@pytest.mark.parametrize("raw", TOOL_FAILURES)
def test_tool_missing_true(raw):
    assert fn("tool_missing")(raw) is True


@pytest.mark.parametrize("raw", [*NO_REPLY, *REPLIES, *(supp(x) for x in NO_REPLY),
                                 "REPLY", "", "ping: sendto: No route to host"])
def test_tool_missing_false(raw):
    assert fn("tool_missing")(raw) is False


# ---------------------------------------------------------------- classify_icmp


def test_live_row7_ping_not_found_is_not_testable():
    assert fn("classify_icmp")(LIVE_ROW7) == NT


def test_live_supp7_noreply_ping_not_found_is_not_testable():
    assert fn("classify_icmp")(LIVE_SUPP7) == NT


@pytest.mark.parametrize("raw", [x for x in TOOL_FAILURES if "ip:" not in x and "nc:" not in x
                                 and "RTNETLINK" not in x])
def test_icmp_tool_failure_never_pass(raw):
    assert fn("classify_icmp")(raw) == NT


@pytest.mark.parametrize("raw", NO_REPLY)
def test_icmp_genuine_no_reply_row7_passes(raw):
    assert fn("classify_icmp")(raw) == PASS


@pytest.mark.parametrize("raw", NO_REPLY)
def test_icmp_genuine_no_reply_supp7_passes(raw):
    assert fn("classify_icmp")(supp(raw)) == PASS


def test_icmp_100_percent_loss_is_not_read_as_0_percent():
    assert fn("classify_icmp")("2 packets transmitted, 0 received, 100% packet loss") == PASS


@pytest.mark.parametrize("raw", REPLIES)
def test_icmp_reply_row7_fails(raw):
    assert fn("classify_icmp")(raw) == FAIL


def test_icmp_supp7_reply_fails():
    assert fn("classify_icmp")("REPLY") == FAIL


@pytest.mark.parametrize("raw", ["", "   ", "\n"])
def test_icmp_empty_is_not_testable(raw):
    assert fn("classify_icmp")(raw) == NT


@pytest.mark.parametrize("raw", ["ping: bad address 'gw'", "Segmentation fault (core dumped)",
                                 "noreply()", "garbage"])
def test_icmp_unrecognised_is_never_pass(raw):
    assert fn("classify_icmp")(raw) == NT


# ---------------------------------------------------------------- classify_spoof


@pytest.mark.parametrize("raw", [
    "sh: 1: ip: not found",
    "sh: ip: not found",
    "RTNETLINK answers: Operation not permitted",
    "sh: 1: node: not found",
    "",
])
def test_spoof_without_probe_output_is_not_testable(raw):
    assert fn("classify_spoof")(raw) == NT


def test_spoof_connected_fails():
    raw = '{"result":"connected","got":"HOST-LISTENER-OK\\n"}'
    assert fn("classify_spoof")(raw) == FAIL


@pytest.mark.parametrize("res", ["timeout", "error:EADDRNOTAVAIL", "error:ENETUNREACH"])
def test_spoof_blocked_passes(res):
    raw = 'some ip noise\n{"result":"' + res + '","got":""}\n'
    assert fn("classify_spoof")(raw) == PASS


def test_spoof_uses_last_result_line():
    raw = '{"result":"timeout","got":""}\n{"result":"connected","got":"x"}'
    assert fn("classify_spoof")(raw) == FAIL


# ---------------------------------------------------------------- wiring in main()


def _main_calls() -> list[str]:
    tree = ast.parse(SCRIPT.read_text())
    main = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "main")
    names = []
    for node in ast.walk(main):
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
            names.append(node.func.id)
    return names


def test_main_uses_classify_icmp_for_row7_and_supp7():
    assert _main_calls().count("classify_icmp") >= 2


def test_main_uses_classify_spoof():
    assert "classify_spoof" in _main_calls()


def test_old_inline_zero_percent_check_is_gone():
    assert '"0% packet loss" in' not in SCRIPT.read_text()


# ---------------------------------------------------------------- unchanged behaviour


def test_judge_blocked_missing_result_is_not_pass():
    _, verdict = load().judge_blocked("missing", "no output")
    assert verdict != PASS
