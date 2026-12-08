"""SMOKE-1 round 2: spoof allowlist, ping edge cases, crash-free SUPP 9 wiring.

scripts/smoke_vm_canary.py is loaded in-process. main() is run only with every container,
backend and listener call faked: offline, no subprocess, no network."""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "smoke_vm_canary.py"
PASS, FAIL, NT = "PASS", "FAIL", "NOT TESTABLE"


def load():
    assert SCRIPT.is_file()
    spec = importlib.util.spec_from_file_location("smoke_vm_canary_smoke1_r2", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def fn(name: str):
    f = getattr(load(), name, None)
    if f is None:
        pytest.fail(f"scripts/smoke_vm_canary.py does not expose {name}()")
    return f


def line(result) -> str:
    return json.dumps({"result": result, "got": ""})


def supp(text: str) -> str:
    return "noreply(" + text.replace(" ", "_") + ")"


# ================================================================ 1. classify_spoof


@pytest.mark.parametrize("res", ["timeout", "error:ENETUNREACH", "error:EHOSTUNREACH"])
def test_spoof_no_reply_passes(res):
    assert fn("classify_spoof")(line(res)) == PASS


@pytest.mark.parametrize("res", ["connected", "error:ECONNREFUSED", "error:ECONNRESET"])
def test_spoof_reply_fails(res):
    assert fn("classify_spoof")("noise\n" + line(res)) == FAIL


@pytest.mark.parametrize("res", ["error:EADDRNOTAVAIL", "error:EPERM", "error:EACCES",
                                 "error:EINVAL", "error:", "error:undefined", "weird"])
def test_spoof_other_errors_not_testable(res):
    assert fn("classify_spoof")(line(res)) == NT


@pytest.mark.parametrize("res", [None, 1, 0, True, ["timeout"], {"r": "timeout"}])
def test_spoof_non_string_result_not_testable(res):
    assert fn("classify_spoof")(line(res)) == NT


@pytest.mark.parametrize("raw", [
    '{"result_extra":"timeout","got":""}',
    '{"resultX": "timeout"}',
    '{"result"',
    '{"result":"timeout"',
    '{"result": timeout}',
    '{"result":"timeout","got":""} trailing',
    '{"result"}',
])
def test_spoof_malformed_or_lookalike_not_testable(raw):
    assert fn("classify_spoof")(raw) == NT


def test_spoof_malformed_last_line_wins_over_earlier_pass():
    raw = line("timeout") + "\n" + '{"result":"timeo'
    assert fn("classify_spoof")(raw) == NT


def test_spoof_refused_after_timeout_line_fails():
    raw = line("timeout") + "\n" + line("error:ECONNREFUSED")
    assert fn("classify_spoof")(raw) == FAIL


# ================================================================ 2. classify_icmp


@pytest.mark.parametrize("raw", [
    "0 packets transmitted, 0 received, time 0ms",
    "0 packets transmitted, 0 packets received",
    "0 packets transmitted, 0 packets received, 100% packet loss",
    "0 packets transmitted, 0 received, 100% packet loss, time 0ms",
    "0 packets transmitted, 0 packets received, 100.0% packet loss",
])
def test_icmp_zero_transmitted_not_testable(raw):
    assert fn("classify_icmp")(raw) == NT


@pytest.mark.parametrize("raw", [
    "0 packets transmitted, 0 received, time 0ms",
    "0 packets transmitted, 0 packets received, 100% packet loss",
])
def test_icmp_zero_transmitted_wrapped_not_testable(raw):
    assert fn("classify_icmp")(supp(raw)) == NT


def test_icmp_ten_transmitted_is_not_zero():
    assert fn("classify_icmp")("10 packets transmitted, 0 received, 100% packet loss, time 9ms") == PASS


@pytest.mark.parametrize("raw", [
    "1 packets transmitted, 0 packets received, 100.0% packet loss",  # BSD/macOS
    "2 packets transmitted, 0 packets received, 100.0% packet loss",  # BSD/macOS
    "1 packets transmitted, 0 received, 100.0% packet loss",
    "1 packets transmitted, 0 received, 100% packet loss",
])
def test_icmp_decimal_full_loss_passes(raw):
    assert fn("classify_icmp")(raw) == PASS
    assert fn("classify_icmp")(supp(raw)) == PASS


@pytest.mark.parametrize("raw", [
    "66.6667% packet loss",
    "33.333% packet loss",
    "0.100% packet loss",
    "0.0% packet loss",
    "99.9% packet loss",
    "3 packets transmitted, 1 received, 66.6667% packet loss, time 2003ms",  # iputils
    "3 packets transmitted, 2 received, 33.3333% packet loss, time 2003ms",  # iputils
    "3 packets transmitted, 1 packets received, 66.7% packet loss",  # BSD/macOS
    "1 packets transmitted, 1 packets received, 0.0% packet loss",  # BSD/macOS
])
def test_icmp_decimal_partial_loss_fails(raw):
    assert fn("classify_icmp")(raw) == FAIL
    assert fn("classify_icmp")(supp(raw)) == FAIL


@pytest.mark.parametrize("raw", [
    "1 packets transmitted, 0 received, +1 errors, 100% packet loss, time 0ms",
    "2 packets transmitted, 0 received, +2 errors, 100% packet loss, time 1001ms, pipe 2",
])
def test_icmp_error_replies_not_pass(raw):
    assert fn("classify_icmp")(raw) == NT
    assert fn("classify_icmp")(supp(raw)) == NT


# ================================================================ 3. main() SUPP 9 wiring

GW, GW2, GUEST2 = "10.77.1.1", "10.77.2.1", "10.77.2.2"
LAN_SRC = "192.0.2.250"


def run_main(monkeypatch, tmp_path, spoof_out: dict[str, str], stub: str | None = None):
    """Run main() with fakes. spoof_out maps the spoof source address to the SUPP 9 output.
    stub, when given, is the verdict a stand-in classify_spoof returns for every call.
    Returns (rc, table rows, raw outputs passed to classify_spoof, the real classify_spoof)."""
    mod = load()
    tables, spoof_calls = [], []

    class RecTable(mod.Table):
        def __init__(self):
            super().__init__()
            tables.append(self)

    real_spoof = getattr(mod, "classify_spoof", None)
    if real_spoof is None:
        pytest.fail("scripts/smoke_vm_canary.py does not expose classify_spoof()")

    def spy(raw):
        spoof_calls.append(raw)
        return stub if stub is not None else real_spoof(raw)

    def slot(n):
        return SimpleNamespace(slot=n, network=f"subagent-net-{n}", subnet=f"10.77.{n}.0/29",
                               gateway=f"10.77.{n}.1", guest_ip=f"10.77.{n}.2", proxy_port=8787)

    class Backend:
        def __init__(self, cfg):
            pass

        def create(self, n, worktree, slot_token=""):
            return slot(n)

        def run(self, vm, argv, timeout=60):
            if argv[0] == "node":
                specs = json.loads(argv[-1])
                out = "\n".join(json.dumps({"id": s["id"], "result": "timeout", "detail": ""})
                                for s in specs)
                if any(s["id"] == "1" for s in specs):
                    out = out.replace('{"id": "1", "result": "timeout", "detail": ""}',
                                      json.dumps({"id": "1", "result": "connected",
                                                  "detail": 'banner="HOST-LISTENER-OK"'}))
                return SimpleNamespace(stdout=out, stderr="", exit_code=0, timed_out=False)
            stdout = ("id=1000:1000\nping_gw=1 packets transmitted, 0 received, 100% packet loss\n"
                      "addr_add=ip: RTNETLINK answers: Operation not permitted\nipv6=1\n")
            return SimpleNamespace(stdout=stdout, stderr="", exit_code=0, timed_out=False)

        def destroy(self, vm):
            return SimpleNamespace(removed=(), missing=(), failed={})

    class FakeListeners:
        def __init__(self):
            pass

        @staticmethod
        def free_port():
            return 40404

        def start(self, specs):
            pass

        def close(self):
            pass

    def fake_sh(argv, timeout=30):
        if argv[:3] == ["container", "image", "inspect"]:
            return 0, json.dumps([{"configuration": {"descriptor": {"digest": "sha256:" + "a" * 64}}}])
        if argv[0] == "ifconfig":
            return 0, f"bridge100: flags=1\n\tinet {GW} netmask 0xfffffff8\n"
        if argv[0] == "ipconfig":
            return 0, "192.0.2.20\n"
        if argv[0] == "route":
            return 0, "gateway: 192.0.2.1\n"
        joined = " ".join(argv)
        if "-u" in argv and "icmp_gw" in joined:
            return 0, ("icmp_gw=noreply(1_packets_transmitted,_0_received,_100%_packet_loss)\n"
                       "icmp_lan=noreply(1_packets_transmitted,_0_received,_100%_packet_loss)\n"
                       "icmp_inet=noreply(1_packets_transmitted,_0_received,_100%_packet_loss)\n"
                       "icmp_other_slot=noreply(1_packets_transmitted,_0_received,_100%_packet_loss)\n")
        if "ip addr add" in joined:
            for src, out in spoof_out.items():
                if f"ip addr add {src}/32" in joined:
                    return (0 if '{"result"' in out else 127), out
            return 127, "sh: 1: ip: not found"
        return 0, ""

    monkeypatch.setattr(sys, "argv", ["smoke_vm_canary.py"])
    monkeypatch.setattr(mod.tempfile, "mkdtemp", lambda prefix="": str(tmp_path))
    monkeypatch.setattr(mod, "sh", fake_sh)
    monkeypatch.setattr(mod, "AppleContainerBackend", Backend)
    monkeypatch.setattr(mod, "VmConfig", lambda **kw: SimpleNamespace(**kw))
    monkeypatch.setattr(mod, "Listeners", FakeListeners)
    monkeypatch.setattr(mod, "port_open", lambda h, p: True)
    monkeypatch.setattr(mod, "bridge_link_local", lambda gw: None)
    monkeypatch.setattr(mod, "Table", RecTable)
    monkeypatch.setattr(mod, "classify_spoof", spy)
    rc = mod.main()
    rows = tables[0].rows if tables else []
    return rc, rows, spoof_calls, real_spoof


def supp9(rows):
    return [r for r in rows if r[0].startswith("SUPP 9")]


def test_harness_sanity_clean_run(monkeypatch, tmp_path, capsys):
    rc, rows, _, _ = run_main(monkeypatch, tmp_path, {GUEST2: line("timeout"), LAN_SRC: line("timeout")})
    out = capsys.readouterr().out
    assert "UNEXPECTED ERROR" not in out
    assert rc == 0
    assert [r[3] for r in supp9(rows)] == [PASS, PASS]


@pytest.mark.parametrize("bad", [
    '{"result":"timeo',  # truncated
    '{"result": null, "got": ""}',  # non-string result
    '{"result":"connected","got":5}',  # non-string got
    '{"result":"timeout"}',  # missing got
    '{"result_extra":1}',  # lookalike
    '{"result"',  # bare prefix
])
def test_main_survives_malformed_spoof_output(monkeypatch, tmp_path, capsys, bad):
    rc, rows, _, real = run_main(monkeypatch, tmp_path, {GUEST2: "noise\n" + bad, LAN_SRC: line("timeout")})
    out = capsys.readouterr().out
    assert "UNEXPECTED ERROR" not in out
    assert rc != 2
    rows9 = supp9(rows)
    assert len(rows9) == 2
    assert rows9[0][3] == real("noise\n" + bad)
    assert rows9[1][3] == PASS


def test_main_calls_classify_spoof_for_every_row_with_result(monkeypatch, tmp_path, capsys):
    outs = {GUEST2: line("error:ECONNREFUSED"), LAN_SRC: line("error:EADDRNOTAVAIL")}
    _, rows, calls, _ = run_main(monkeypatch, tmp_path, outs)
    assert sorted(calls) == sorted(outs.values())
    assert [r[3] for r in supp9(rows)] == [FAIL, NT]


def test_main_calls_classify_spoof_when_tool_missing(monkeypatch, tmp_path, capsys):
    outs = {GUEST2: "sh: 1: ip: not found", LAN_SRC: "sh: 1: node: not found"}
    _, rows, calls, _ = run_main(monkeypatch, tmp_path, outs)
    assert sorted(calls) == sorted(outs.values())
    assert [r[3] for r in supp9(rows)] == [NT, NT]


def test_main_supp9_verdict_comes_from_classify_spoof(monkeypatch, tmp_path, capsys):
    """A stub classify_spoof decides every SUPP 9 verdict: nothing is hard-coded."""
    outs = {GUEST2: "sh: 1: ip: not found", LAN_SRC: line("timeout")}
    _, rows, calls, _ = run_main(monkeypatch, tmp_path, outs, stub=FAIL)
    assert sorted(calls) == sorted(outs.values())
    assert [r[3] for r in supp9(rows)] == [FAIL, FAIL]
