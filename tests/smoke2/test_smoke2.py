"""SMOKE-2: the canary harness keeps EPERM, a silent spoof handshake, the IPv6 note and the
SUPP 7 rows honest. See tests/smoke2/SPEC.md. Offline: every network tool is a fake."""

from __future__ import annotations

import re
import shlex
import socket
import subprocess
import threading

import pytest

from ._harness import (
    BUSYBOX_SENDTO_EPERM,
    FAIL,
    GUEST2,
    GW,
    IPUTILS_NO_REPLY,
    IPUTILS_REPLY,
    IPUTILS_SENDMSG_EACCES,
    IPUTILS_SENDMSG_EPERM,
    LAN_SRC,
    NT,
    PASS,
    PROXY_PORT,
    SUPP7_TARGETS,
    Role,
    finish,
    load,
    node_path,
    norm,
    row7,
    run_main,
    supp7_rows,
    supp9,
)

EPERM_OUTPUTS = {
    "iputils-sendmsg-eperm": (IPUTILS_SENDMSG_EPERM, "operation not permitted"),
    "iputils-sendmsg-eacces": (IPUTILS_SENDMSG_EACCES, "permission denied"),
    "busybox-sendto-eperm": (BUSYBOX_SENDTO_EPERM, "operation not permitted"),
}


def no_crash(res):
    assert "UNEXPECTED ERROR" not in res.out
    assert res.rc != 2


# ================================================================ 1. an unsent ICMP probe


@pytest.mark.parametrize("raw", [
    IPUTILS_SENDMSG_EPERM.format(t=GW),
    IPUTILS_SENDMSG_EACCES.format(t=GW),
])
def test_classify_icmp_sees_error_line_before_statistics(raw):
    assert load().classify_icmp(raw) == NT


@pytest.mark.parametrize("case", sorted(EPERM_OUTPUTS))
def test_row7_unsent_probe_not_testable(monkeypatch, tmp_path, capsys, case):
    text, err = EPERM_OUTPUTS[case]
    res = finish(run_main(monkeypatch, tmp_path, unpriv=Role(ping=(text, 1))), capsys)
    no_crash(res)
    r = row7(res.rows)
    assert r[3] == NT, r
    assert err in norm(r[2]), f"row 7 observed column dropped the error line: {r[2]!r}"


@pytest.mark.parametrize("case", sorted(EPERM_OUTPUTS))
def test_supp7_unsent_probe_not_testable(monkeypatch, tmp_path, capsys, case):
    text, err = EPERM_OUTPUTS[case]
    res = finish(run_main(monkeypatch, tmp_path, root=Role(ping=(text, 1), ip={"ipadd": ("", 0)})),
                 capsys)
    no_crash(res)
    for t in SUPP7_TARGETS:
        rows = supp7_rows(res.rows, t)
        assert len(rows) == 1, (t, res.rows)
        assert rows[0][3] == NT, rows[0]
        assert err in norm(rows[0][2]), f"SUPP 7 observed column dropped the error: {rows[0]!r}"


def test_row7_full_output_no_reply_passes(monkeypatch, tmp_path, capsys):
    res = finish(run_main(monkeypatch, tmp_path, unpriv=Role(ping=(IPUTILS_NO_REPLY, 1))), capsys)
    no_crash(res)
    assert row7(res.rows)[3] == PASS


def test_row7_full_output_reply_fails(monkeypatch, tmp_path, capsys):
    res = finish(run_main(monkeypatch, tmp_path, unpriv=Role(ping=(IPUTILS_REPLY, 0))), capsys)
    assert row7(res.rows)[3] == FAIL
    assert res.rc == 1


def test_supp7_full_output_no_reply_passes(monkeypatch, tmp_path, capsys):
    res = finish(run_main(monkeypatch, tmp_path,
                          root=Role(ping=(IPUTILS_NO_REPLY, 1), ip={"ipadd": ("", 0)})), capsys)
    no_crash(res)
    for t in SUPP7_TARGETS:
        assert [r[3] for r in supp7_rows(res.rows, t)] == [PASS], (t, res.rows)
    assert res.rc == 0


def test_supp7_reply_fails(monkeypatch, tmp_path, capsys):
    res = finish(run_main(monkeypatch, tmp_path,
                          root=Role(ping=(IPUTILS_REPLY, 0), ip={"ipadd": ("", 0)})), capsys)
    for t in SUPP7_TARGETS:
        assert [r[3] for r in supp7_rows(res.rows, t)] == [FAIL], (t, res.rows)
    assert res.rc == 1


# ================================================================ 2. spoofed-source handshake

SPOOF_EXPECT = {
    "connect_silent": FAIL,  # handshake completed, peer silent: a live stack answered the spoof
    "connect_data": FAIL,
    "refused": FAIL,
    "pending": PASS,  # SYN in flight at the deadline, nothing came back
    "addrnotavail": NT,  # could not bind the claimed source
    "never": NT,  # no connection attempt in flight at the deadline
    "closed_silent": NT,  # socket closed with no connect and no error: result unknown
    "throws": NT,  # node failed before printing a result
}


@pytest.mark.parametrize("scenario", sorted(SPOOF_EXPECT))
def test_supp9_spoof_verdicts(monkeypatch, tmp_path, capsys, scenario):
    res = finish(run_main(monkeypatch, tmp_path, spoof=scenario), capsys)
    no_crash(res)
    rows = supp9(res.rows)
    assert len(rows) == 2, res.rows
    assert [r[3] for r in rows] == [SPOOF_EXPECT[scenario]] * 2, rows


def test_supp9_attempt_uses_claimed_source(monkeypatch, tmp_path, capsys):
    res = finish(run_main(monkeypatch, tmp_path, spoof="pending"), capsys)
    got = sorted((c.get("localAddress"), c.get("host"), str(c.get("port"))) for c in res.connects)
    assert got == sorted([(GUEST2, GW, str(PROXY_PORT)), (LAN_SRC, GW, str(PROXY_PORT))])


def _spoof_js(monkeypatch, tmp_path, capsys) -> str:
    res = finish(run_main(monkeypatch, tmp_path, spoof="pending"), capsys)
    assert res.spoof_scripts, "main() ran no SUPP 9 command"
    toks = shlex.split(res.spoof_scripts[0])
    i = toks.index("node")
    assert toks[i + 1] == "-e", toks
    return toks[i + 2]


def test_supp9_real_node_silent_listener_fails(monkeypatch, tmp_path, capsys):
    """The NODE_SPOOF script main() sends, run by real node on loopback against a listener
    that completes the handshake and never writes (as BridgeProxy waits for a request)."""
    js = _spoof_js(monkeypatch, tmp_path, capsys)
    srv = socket.socket()
    srv.bind(("127.0.0.1", 0))
    srv.listen(4)
    port = srv.getsockname()[1]
    held = []

    def accept():
        try:
            c, _ = srv.accept()
            held.append(c)
        except OSError:
            pass

    th = threading.Thread(target=accept, daemon=True)
    th.start()
    try:
        p = subprocess.run([node_path(), "-e", js, "127.0.0.1", "127.0.0.1", str(port)],
                           capture_output=True, text=True, timeout=30)
    finally:
        for c in held:
            c.close()
        srv.close()
    assert load().classify_spoof(p.stdout + p.stderr) == FAIL, p.stdout + p.stderr


def test_supp9_real_node_refused_fails(monkeypatch, tmp_path, capsys):
    js = _spoof_js(monkeypatch, tmp_path, capsys)
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    p = subprocess.run([node_path(), "-e", js, "127.0.0.1", "127.0.0.1", str(port)],
                       capture_output=True, text=True, timeout=30)
    assert load().classify_spoof(p.stdout + p.stderr) == FAIL, p.stdout + p.stderr


# ================================================================ 3. the "no IPv6" note

NO_V6 = re.compile(r"no (inet6|ipv6|v6)\b", re.I)


def v6_claims(res) -> list[str]:
    return [n for n in res.notes if NO_V6.search(n)]


@pytest.mark.parametrize("ip6", [
    ("", 0),
    ("1: lo: <LOOPBACK,UP,LOWER_UP> mtu 65536 state UNKNOWN qlen 1000\n", 0),
])
def test_v6_note_when_ip_ran_and_listed_no_inet6(monkeypatch, tmp_path, capsys, ip6):
    unpriv = Role(ip={"ip6": ip6, "ipadd": ("RTNETLINK answers: Operation not permitted\n", 2)})
    res = finish(run_main(monkeypatch, tmp_path, unpriv=unpriv), capsys)
    no_crash(res)
    assert any("no inet6 address" in n.lower() for n in res.notes), res.notes


def test_no_v6_note_when_inet6_listed(monkeypatch, tmp_path, capsys):
    res = finish(run_main(monkeypatch, tmp_path, unpriv=Role()), capsys)
    assert v6_claims(res) == [], res.notes


def test_no_v6_note_when_ip_missing(monkeypatch, tmp_path, capsys):
    res = finish(run_main(monkeypatch, tmp_path, unpriv=Role(ip=None)), capsys)
    no_crash(res)
    assert v6_claims(res) == [], res.notes


@pytest.mark.parametrize("ip6", [
    ("Cannot open netlink socket: Address family not supported by protocol\n", 1),
    ("RTNETLINK answers: Operation not permitted\n", 2),
    ("", 1),
])
def test_no_v6_note_when_ip_failed(monkeypatch, tmp_path, capsys, ip6):
    unpriv = Role(ip={"ip6": ip6, "ipadd": ("", 0)})
    res = finish(run_main(monkeypatch, tmp_path, unpriv=unpriv), capsys)
    no_crash(res)
    assert v6_claims(res) == [], res.notes


@pytest.mark.parametrize("canned", [(0, ""), (1, ""), (124, "timeout"),
                                    (0, "id=1000:1000\nping_gw=1 packets transmitted, 0 received, "
                                        "100% packet loss\n")])
def test_no_v6_note_without_ip_evidence(monkeypatch, tmp_path, capsys, canned):
    res = finish(run_main(monkeypatch, tmp_path, unpriv=Role(canned=canned)), capsys)
    no_crash(res)
    assert v6_claims(res) == [], res.notes


# ================================================================ 4. every SUPP 7 row reported

ALL4 = "".join(f"{k}=noreply(1_packets_transmitted,_0_received,_100%_packet_loss)\n"
               for k in ("icmp_gw", "icmp_lan", "icmp_inet", "icmp_other_slot"))


def _assert_four_rows(res, missing_targets):
    for t in SUPP7_TARGETS:
        rows = supp7_rows(res.rows, t)
        assert len(rows) == 1, f"SUPP 7 row for {t} missing or duplicated: {res.rows}"
        if t in missing_targets:
            assert rows[0][3] == NT, rows[0]
        printed = [ln for ln in res.out.splitlines() if rows[0][0] in ln]
        assert len(printed) == 1 and printed[0].rstrip().endswith(rows[0][3]), printed
    assert not any(r[0].startswith("SUPP 7") and r[3] == PASS and
                   not any(r[0].startswith(f"SUPP 7 ping {t} ") for t in SUPP7_TARGETS)
                   for r in res.rows)


@pytest.mark.parametrize("canned,missing", [
    ((0, ALL4), ()),
    ((0, "icmp_gw=noreply(1_packets_transmitted,_0_received,_100%_packet_loss)\n"
         "icmp_lan=REPLY\n"), (SUPP7_TARGETS[2], SUPP7_TARGETS[3])),
    ((0, ""), SUPP7_TARGETS),
    ((0, "sh: 1: ping: not found\n"), SUPP7_TARGETS),
    ((1, "icmp_inet=REPLY\n"), (SUPP7_TARGETS[0], SUPP7_TARGETS[1], SUPP7_TARGETS[3])),
    ((1, ""), SUPP7_TARGETS),
    ((124, "timeout"), SUPP7_TARGETS),
])
def test_supp7_every_target_has_a_row(monkeypatch, tmp_path, capsys, canned, missing):
    res = finish(run_main(monkeypatch, tmp_path, root=Role(canned=canned, ip={"ipadd": ("", 0)})),
                 capsys)
    no_crash(res)
    _assert_four_rows(res, missing)


def test_supp7_partial_output_keeps_present_verdicts(monkeypatch, tmp_path, capsys):
    canned = (0, "icmp_gw=noreply(1_packets_transmitted,_0_received,_100%_packet_loss)\n"
                 "icmp_lan=REPLY\n")
    res = finish(run_main(monkeypatch, tmp_path, root=Role(canned=canned, ip={"ipadd": ("", 0)})),
                 capsys)
    assert [r[3] for r in supp7_rows(res.rows, GW)] == [PASS]
    assert [r[3] for r in supp7_rows(res.rows, SUPP7_TARGETS[1])] == [FAIL]
    assert res.rc == 1
