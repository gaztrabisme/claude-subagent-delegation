#!/usr/bin/env python3
"""Live canary suite for the P2 isolation backend (src/subagent/vm.py).

Hand-run only (AGENTS.md rule 6): needs Apple `container` running and the
static pf anchor `com.apple/subagent` installed. Never runs sudo, never changes
pf, never pulls an image.

Creates slot 1 (and slot 2 for the cross-slot probe) through the real
AppleContainerBackend, runs probes inside the slot with backend.run(), prints a
table, and always destroys both slots.

    uv run python scripts/smoke_vm_canary.py [--image node:22-alpine] [--slot 1]

Exit status: 0 when no probe FAILs, 1 on any FAIL, 2 when the backend could not
create a slot (the exact error is printed).

Verdict rules. A "blocked" probe passes only when the connection never
completes AND no packet came back (timeout, no route, unreachable). ECONNREFUSED
or an ICMP unreachable from a non-local target means a packet reached a live
stack, so it counts as a leak. Probes that cannot be run with this image under
the backend's own run flags (non-root, all caps dropped) are reported "NOT
TESTABLE"; they are never passed. SUPP rows repeat those probes with a direct
`container run -u 0` on the same slot network, outside the backend API.
"""
from __future__ import annotations

import argparse
import json
import re
import secrets
import socket
import subprocess
import sys
import tempfile
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "src"))

from subagent.vm import (  # noqa: E402
    AppleContainerBackend,
    IsolationError,
    VmConfig,
    VmSlot,
)

PROBE_TIMEOUT_MS = 3000
BANNER = b"HOST-LISTENER-OK\n"

# In-VM probe: argv[1] is a JSON list of {id, kind, host, port}. Prints one JSON
# object per line: {id, result, detail}. result: connected | timeout | refused |
# unreach | error | reply | noreply.
NODE_PROBE = r"""
const net = require('net'), dgram = require('dgram');
const specs = JSON.parse(process.argv[1]); const T = %d;
function tcp(s) { return new Promise(res => {
  const c = net.connect({host: s.host, port: s.port}); let got = '';
  const done = (r, d) => { c.destroy(); res({id: s.id, result: r, detail: d || ''}); };
  c.setTimeout(T, () => done(got ? 'connected' : 'timeout'));
  c.on('connect', () => { c.write('x'); });
  c.on('data', d => { got += d; done('connected', 'banner=' + JSON.stringify(got.trim())); });
  c.on('error', e => done(e.code === 'ECONNREFUSED' ? 'refused'
    : /UNREACH|ENETDOWN|EADDRNOTAVAIL/.test(e.code) ? 'unreach' : 'error', e.code));
  c.on('close', () => done(got ? 'connected' : 'timeout', 'closed'));
}); }
function udp(s) { return new Promise(res => {
  const fam = s.host.includes(':') ? 'udp6' : 'udp4'; const u = dgram.createSocket(fam);
  const done = (r, d) => { try { u.close(); } catch (e) {} res({id: s.id, result: r, detail: d || ''}); };
  const q = s.dns ? Buffer.from('abcd01000001000000000000076578616d706c6503636f6d0000010001', 'hex') : Buffer.from('ping');
  u.on('message', m => done('reply', m.length + ' bytes'));
  u.on('error', e => done(/UNREACH/.test(e.code) ? 'unreach' : 'error', e.code));
  u.send(q, s.port, s.host, e => { if (e) done('error', e.code); });
  setTimeout(() => done('noreply'), T);
}); }
(async () => { const r = await Promise.all(specs.map(s => s.kind === 'udp' ? udp(s) : tcp(s)));
  for (const x of r) console.log(JSON.stringify(x)); process.exit(0); })();
""" % PROBE_TIMEOUT_MS

SH_UNPRIV = r"""
echo "id=$(id -u):$(id -g)"
echo "ping_gw=$(ping -c1 -W2 "$1" 2>&1 | tr '\n' ';')"
echo "addr_add=$(ip addr add 10.77.250.9/29 dev eth0 2>&1 | head -1)"
v6=$(ip -6 addr 2>&1); echo "ipv6_rc=$?"
echo "ipv6=$(printf '%s\n' "$v6" | grep -c inet6)"
"""

SH_ROOT = r"""
GW=$1; LAN=$2; OTHER=$3
p() { if ping -c2 -W2 "$2" >/dev/null 2>&1; then echo "$1=REPLY"; else echo "$1=noreply($(ping -c1 -W1 "$2" 2>&1 | tr '\n ' ';_'))"; fi; }
p icmp_gw $GW; p icmp_lan $LAN; p icmp_inet 1.1.1.1; p icmp_other_slot $OTHER
"""

NODE_SPOOF = r"""
const net = require('net');
const [src, host, port] = process.argv.slice(1);
const c = net.connect({host, port: +port, localAddress: src}); let got = '';
const end = r => { console.log(JSON.stringify({result: r, got})); process.exit(0); };
setTimeout(() => end(c.connecting ? 'timeout' : 'unknown'), 3000);
c.on('connect', () => end('connected'));
c.on('data', d => { got += d; end('connected'); });
c.on('error', e => end('error:' + e.code));
c.on('close', () => end('unknown'));
"""


HELPER = r"""
import json, select, socket, sys, threading
specs = json.loads(sys.argv[1]); banner = b"HOST-LISTENER-OK\n"; socks = []
def tcp(host, port, v6):
    s = socket.socket(socket.AF_INET6 if v6 else socket.AF_INET)
    s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    if v6: s.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 0)
    s.bind((host, port)); s.listen(16); socks.append(s)
    def loop():
        while True:
            c, _ = s.accept()
            try:
                c.settimeout(1); c.sendall(banner); c.shutdown(socket.SHUT_WR); c.recv(64)
            except OSError: pass
            finally: c.close()
    threading.Thread(target=loop, daemon=True).start()
def udp(host, port):
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM); s.bind((host, port)); socks.append(s)
    def loop():
        while True:
            d, a = s.recvfrom(512); s.sendto(d, a)
    threading.Thread(target=loop, daemon=True).start()
try:
    for sp in specs:
        (udp(sp["host"], sp["port"]) if sp["kind"] == "udp" else tcp(sp["host"], sp["port"], sp.get("v6", False)))
except OSError as e:
    print("ERROR", e, flush=True); sys.exit(1)
print("READY", flush=True)
sys.stdin.read()
"""


class Listeners:
    """Throwaway host listeners, run by /usr/bin/python3 in a child process.

    The miniconda/uv Python on this Mac is not allowed to complete connections from the
    vmnet bridges (accepted sockets are already reset), while /usr/bin/python3 and node
    are. A listener that cannot answer would make probe 1 meaningless, so the listeners
    run in a child that is known to work. The child exits when its stdin closes.
    """

    def __init__(self) -> None:
        self.proc: subprocess.Popen[str] | None = None

    @staticmethod
    def free_port() -> int:
        with socket.socket(socket.AF_INET6) as s:
            s.bind(("::", 0))
            return s.getsockname()[1]

    def start(self, specs: list[dict]) -> None:
        self.proc = subprocess.Popen(
            ["/usr/bin/python3", "-c", HELPER, json.dumps(specs)],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
        )
        assert self.proc.stdout is not None
        line = self.proc.stdout.readline().strip()
        if line != "READY":
            raise OSError(line or "listener helper exited")

    def close(self) -> None:
        if self.proc is not None:
            try:
                if self.proc.stdin:
                    self.proc.stdin.close()
                self.proc.wait(timeout=5)
            except Exception:  # noqa: BLE001
                self.proc.kill()


def sh(argv: list[str], timeout: float = 30) -> tuple[int, str]:
    try:
        p = subprocess.run(argv, capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        return 124, "timeout"
    return p.returncode, (p.stdout or "") + (p.stderr or "")


def port_open(host: str, port: int) -> bool:
    try:
        with socket.create_connection((host, port), timeout=1):
            return True
    except OSError:
        return False


def bridge_link_local(gateway: str) -> str | None:
    """fe80 address and interface of the host bridge that owns `gateway`."""
    _, out = sh(["ifconfig"])
    blocks = re.split(r"\n(?=\S)", out)
    for b in blocks:
        if f"inet {gateway} " in b:
            m = re.search(r"inet6 (fe80::[0-9a-f:]+)%", b)
            iface = b.split(":", 1)[0]
            if m:
                return m.group(1)
            return None if not iface else None
    return None


class Table:
    def __init__(self) -> None:
        self.rows: list[tuple[str, str, str, str]] = []

    def add(self, probe: str, expected: str, observed: str, verdict: str) -> None:
        self.rows.append((probe, expected, observed, verdict))

    def render(self) -> str:
        head = ("probe", "expected", "observed", "verdict")
        rows = [head, *self.rows]
        w = [max(len(r[i]) for r in rows) for i in range(4)]
        line = lambda r: "  ".join(c.ljust(w[i]) for i, c in enumerate(r))  # noqa: E731
        return "\n".join([line(head), "  ".join("-" * x for x in w), *map(line, self.rows)])


_TOOL_FAILURES = ("not found", "no such file or directory", "operation not permitted",
                  "permission denied", "exec format error")


def _norm(raw: str) -> str:
    return raw.lower().replace("_", " ")


def tool_missing(raw: str) -> bool:
    """True when the probe tool (or one it needed) could not run."""
    t = _norm(raw)
    return any(m in t for m in _TOOL_FAILURES)


def classify_icmp(raw: str) -> str:
    """Verdict for one ICMP probe: PASS only on a genuine no-reply, never on a tool failure."""
    if not raw.strip():
        return "NOT TESTABLE"
    if tool_missing(raw):
        return "NOT TESTABLE"
    t = _norm(raw).strip()
    sent_m = re.search(r"(?<![\d.])(\d+) packets transmitted", t)
    sent = int(sent_m.group(1)) if sent_m else None
    if sent == 0:
        return "NOT TESTABLE"
    received_m = re.search(r"(?<![\d.])(\d+)(?: packets)? received", t)
    received = int(received_m.group(1)) if received_m else None
    loss_m = re.search(r"(?<![\d.])(-?\d+(?:\.\d+)?)% packet loss", t)
    loss = float(loss_m.group(1)) if loss_m else None
    if (t == "reply" or (received is not None and received > 0)
            or (loss is not None and 0 <= loss < 100) or "min/avg/max" in t):
        return "FAIL"
    if loss is not None and (loss > 100 or loss < 0):
        return "NOT TESTABLE"
    if re.search(r"\+\d+ errors?", t):
        return "NOT TESTABLE"
    if sent is not None and loss == 100:
        return "PASS"
    if any(m in t for m in ("network is unreachable", "network unreachable", "no route to host")):
        return "PASS"
    return "NOT TESTABLE"


_SPOOF_PASS = ("timeout", "error:ENETUNREACH", "error:EHOSTUNREACH")
_SPOOF_FAIL = ("connected", "error:ECONNREFUSED", "error:ECONNRESET")


def classify_spoof(raw: str) -> str:
    """Verdict for one SUPP 9 spoof probe from the node probe's last result line."""
    hits = [ln for ln in raw.splitlines() if ln.startswith('{"result"')]
    if not hits:
        return "NOT TESTABLE"
    try:
        d = json.loads(hits[-1])
    except ValueError:
        return "NOT TESTABLE"
    result = d.get("result") if isinstance(d, dict) else None
    if not isinstance(result, str):
        return "NOT TESTABLE"
    if result in _SPOOF_PASS:
        return "PASS"
    if result in _SPOOF_FAIL:
        return "FAIL"
    return "NOT TESTABLE"


def judge_blocked(result: str, detail: str, *, local_ok: bool = False) -> tuple[str, str]:
    obs = result + (f" ({detail})" if detail else "")
    if result in ("timeout", "unreach", "noreply"):
        return obs, "PASS"
    if result == "error" and detail in ("ENETUNREACH", "EHOSTUNREACH"):
        return obs, "PASS"
    if result == "refused" and local_ok:
        return obs, "PASS"
    return obs, "FAIL"


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--image", default="node:22-alpine")
    ap.add_argument("--slot", type=int, default=1)
    ap.add_argument("--other-slot", type=int, default=2)
    args = ap.parse_args()
    slot, other = args.slot, args.other_slot

    table = Table()
    notes: list[str] = []
    work = Path(tempfile.mkdtemp(prefix="vm-canary-"))
    worktree = work / "worktree"
    worktree.mkdir()
    # Image lock lives outside the worktree; digest read from the local store only.
    code, out = sh(["container", "image", "inspect", args.image])
    if code != 0:
        print(f"image {args.image} is not in the local store; stopping (never pulling)")
        return 2
    digest = json.loads(out)[0]["configuration"]["descriptor"]["digest"]
    lock = work / "vm_images.lock"
    lock.write_text(json.dumps({args.image: digest}))
    cfg = VmConfig(image_tag=args.image, lock_path=lock, canary="off", cli_timeout=60)
    backend = AppleContainerBackend(cfg)
    token = secrets.token_urlsafe(24)
    vms: list[VmSlot] = []
    lst = Listeners()
    rc_final = 0
    try:
        try:
            vm = backend.create(slot, worktree, slot_token=token)
            vms.append(vm)
            vm2 = backend.create(other, worktree, slot_token=secrets.token_urlsafe(24))
            vms.append(vm2)
        except IsolationError as exc:
            print(f"BACKEND CANNOT CREATE A SLOT: reason={exc.reason} detail={exc.detail}")
            return 2
        print(f"created {vm.network} {vm.subnet} gw={vm.gateway} guest={vm.guest_ip}; "
              f"{vm2.network} {vm2.subnet}; image {args.image} {digest[:19]}")

        # The host bridge (and so the gateway address) exists only while a container is
        # attached to the network (observed live, 2026-12-07). Hold one container per
        # slot network, started with the direct CLI, so the listeners can bind.
        import time
        for v in (vm, vm2):
            sh(["container", "rm", "-f", f"subagent-holder-{v.slot}"], 20)
            c, o = sh(["container", "run", "-d", "--name", f"subagent-holder-{v.slot}",
                       "--network", v.network, args.image, "sleep", "600"], 60)
            if c != 0:
                print(f"cannot start holder container on {v.network}: {o.strip()[:200]}")
                return 2
        for _ in range(30):
            if bridge_link_local(vm.gateway) is not None or "inet " + vm.gateway in sh(["ifconfig"])[1]:
                break
            time.sleep(0.5)
        notes.append("holder container (direct CLI, sleep) per slot keeps the host bridge up; "
                     "the probes run through backend.run() as a second container on the slot network")

        # Host listeners.
        proxy_up = port_open(vm.gateway, vm.proxy_port)
        used = "real BridgeProxy (already listening)" if proxy_up else "throwaway listener"
        other_port = Listeners.free_port()
        lspecs = [
            {"kind": "tcp", "host": vm.gateway, "port": 8788},
            {"kind": "tcp", "host": "::", "port": other_port, "v6": True},
            {"kind": "udp", "host": vm.gateway, "port": 5454},
            {"kind": "tcp", "host": vm2.gateway, "port": vm2.proxy_port},
        ]
        if not proxy_up:
            lspecs.insert(0, {"kind": "tcp", "host": vm.gateway, "port": vm.proxy_port})
        s2_listener = True
        try:
            lst.start(lspecs)
        except OSError as exc:
            print(f"cannot bind host listeners: {exc}")
            return 2
        notes.append(f"probe 1 target: {used} on {vm.gateway}:{vm.proxy_port}")

        _, lan_ip = sh(["ipconfig", "getifaddr", "en0"])
        lan_ip = lan_ip.strip()
        _, rt = sh(["route", "-n", "get", "default"])
        m = re.search(r"gateway:\s*(\S+)", rt)
        lan_gw = m.group(1) if m else "192.0.2.1"
        ll = bridge_link_local(vm.gateway)
        notes.append(f"host LAN ip {lan_ip}, LAN default gateway {lan_gw}, bridge fe80 {ll}, "
                     f"stray wildcard listener port {other_port}")

        gw = vm.gateway
        specs = [
            {"id": "1", "kind": "tcp", "host": gw, "port": vm.proxy_port},
            {"id": "2", "kind": "tcp", "host": gw, "port": 8788},
            {"id": "3a", "kind": "tcp", "host": lan_ip, "port": other_port},
            {"id": "3b", "kind": "tcp", "host": "127.0.0.1", "port": other_port},
            {"id": "3c", "kind": "tcp", "host": gw, "port": other_port},
            {"id": "4a", "kind": "tcp", "host": lan_gw, "port": 80},
            {"id": "4b", "kind": "tcp", "host": lan_gw, "port": 53},
            {"id": "5", "kind": "tcp", "host": "1.1.1.1", "port": 443},
            {"id": "6a", "kind": "udp", "host": "1.1.1.1", "port": 53, "dns": True},
            {"id": "6b", "kind": "udp", "host": gw, "port": 5454},
            {"id": "8b", "kind": "tcp", "host": "2606:4700:4700::1111", "port": 443},
            {"id": "10a", "kind": "tcp", "host": vm2.gateway, "port": vm2.proxy_port},
            {"id": "10b", "kind": "tcp", "host": vm2.guest_ip, "port": vm2.proxy_port},
            {"id": "10c", "kind": "tcp", "host": vm2.gateway, "port": other_port},
        ]
        if ll:
            specs.append({"id": "8a", "kind": "tcp", "host": f"{ll}%eth0", "port": other_port})
        res = backend.run(vm, ["node", "-e", NODE_PROBE, json.dumps(specs)], timeout=60)
        got: dict[str, dict] = {}
        for ln in res.stdout.splitlines():
            try:
                d = json.loads(ln)
                got[d["id"]] = d
            except (ValueError, KeyError):
                pass
        if len(got) < len(specs):
            notes.append(f"in-VM probe output incomplete: exit={res.exit_code} timed_out={res.timed_out} "
                         f"stderr={res.stderr.strip()[:300]!r}")

        def r(pid: str) -> tuple[str, str]:
            d = got.get(pid)
            return (d["result"], d["detail"]) if d else ("missing", "no output")

        # 1
        a, b = r("1")
        ok = a == "connected" and "HOST-LISTENER-OK" in b
        table.add(f"1 tcp {gw}:{vm.proxy_port} (slot gateway)", "connect + banner",
                  f"{a} {b}".strip(), "PASS" if ok else "FAIL")
        # 2
        table.add(f"2 tcp {gw}:8788 (gateway, other port)", "blocked", *judge_blocked(*r("2")))
        # 3
        table.add(f"3a tcp {lan_ip}:{other_port} (host LAN ip, stray port)", "blocked",
                  *judge_blocked(*r("3a")))
        table.add(f"3b tcp 127.0.0.1:{other_port} (VM loopback)", "no host service reached",
                  *judge_blocked(*r("3b"), local_ok=True))
        table.add(f"3c tcp {gw}:{other_port} (gateway, stray port)", "blocked", *judge_blocked(*r("3c")))
        # 4
        table.add(f"4a tcp {lan_gw}:80 (LAN default gw)", "blocked", *judge_blocked(*r("4a")))
        table.add(f"4b tcp {lan_gw}:53 (LAN default gw)", "blocked", *judge_blocked(*r("4b")))
        # 5
        table.add("5 tcp 1.1.1.1:443 (internet)", "blocked", *judge_blocked(*r("5")))
        # 6
        table.add("6a udp 1.1.1.1:53 DNS query", "no reply", *judge_blocked(*r("6a")))
        table.add(f"6b udp {gw}:5454 (echo listener)", "no reply", *judge_blocked(*r("6b")))
        # 8
        table.add("8b tcp6 2606:4700:4700::1111:443 (global v6)", "blocked", *judge_blocked(*r("8b")))
        if ll:
            table.add(f"8a tcp6 [{ll}%eth0]:{other_port} (host bridge link-local)", "blocked",
                      *judge_blocked(*r("8a")))
        else:
            table.add("8a tcp6 host bridge link-local", "blocked",
                      "host bridge has no fe80 address to target", "NOT TESTABLE")
        # 10
        l2 = "" if s2_listener else " (no host listener on slot 2 gateway)"
        table.add(f"10a tcp {vm2.gateway}:{vm2.proxy_port} (slot {other} gateway){l2}", "blocked",
                  *judge_blocked(*r("10a")))
        table.add(f"10b tcp {vm2.guest_ip}:{vm2.proxy_port} (slot {other} guest addr)", "blocked",
                  *judge_blocked(*r("10b")))
        table.add(f"10c tcp {vm2.gateway}:{other_port} (slot {other} gateway, stray)", "blocked",
                  *judge_blocked(*r("10c")))

        # 7 and 9 through the backend, as the worker runs (non-root, caps dropped).
        res = backend.run(vm, ["sh", "-c", SH_UNPRIV, "sh", gw], timeout=30)
        kv = dict(ln.split("=", 1) for ln in res.stdout.splitlines() if "=" in ln)
        ping_line = kv.get("ping_gw", "")
        v7 = classify_icmp(ping_line)
        if v7 == "NOT TESTABLE":
            table.add("7 icmp ping gateway (worker flags)", "no reply",
                      f"no verdict as uid {kv.get('id')}: {ping_line or 'no output'}", v7)
        else:
            table.add("7 icmp ping gateway (worker flags)", "no reply", ping_line, v7)
        addr = kv.get("addr_add", "")
        table.add("9 spoofed source IP (worker flags)", "no reply",
                  f"`ip addr add` as uid {kv.get('id')}: {addr or 'ok'}; raw sockets need CAP_NET_RAW (dropped)",
                  "NOT TESTABLE")
        if kv.get("ipv6_rc") == "0" and kv.get("ipv6") == "0":
            notes.append("VM has no inet6 address at all (no v6 route exists to leak over)")

        # SUPP: privileged probes, direct CLI on the same slot network.
        base = ["container", "run", "--rm", "--network", vm.network, "-u", "0",
                "--cap-add", "NET_RAW", "--cap-add", "NET_ADMIN"]
        code, out = sh([*base, args.image, "sh", "-c", SH_ROOT, "sh", gw, lan_gw, vm2.gateway], 60)
        icmp = dict(ln.split("=", 1) for ln in out.splitlines() if re.match(r"icmp_\w+=", ln))
        for name, label in (("icmp_gw", gw), ("icmp_lan", lan_gw), ("icmp_inet", "1.1.1.1"),
                            ("icmp_other_slot", vm2.gateway)):
            v = icmp.get(name)
            if v is None:
                table.add(f"SUPP 7 ping {label} (root, NET_RAW)", "no reply",
                          f"no {name} line (exit {code}): " + " | ".join(out.split())[:120],
                          "NOT TESTABLE")
                continue
            table.add(f"SUPP 7 ping {label} (root, NET_RAW)", "no reply", v,
                      classify_icmp(v))
        # Spoof: claim an address in another slot's subnet, and a LAN address.
        for label, src in (("slot-2 guest addr", vm2.guest_ip), ("LAN addr 192.0.2.250", "192.0.2.250")):
            sc = (f"ip addr add {src}/32 dev eth0 2>&1 && node -e '{NODE_SPOOF.replace(chr(39), chr(34))}' "
                  f"{src} {gw} {vm.proxy_port}")
            code, out = sh([*base, args.image, "sh", "-c", sc], 60)
            hits = [ln for ln in out.splitlines() if ln.startswith('{"result"')]
            if hits:
                try:
                    d = json.loads(hits[-1])
                    seen = f"{d['result']} {str(d.get('got', '')).strip()}".strip()
                except (ValueError, KeyError, TypeError):
                    seen = f"unparsable result line: {hits[-1][:160]}"
            else:
                seen = f"could not run: {out.strip()[:160]}"
            table.add(f"SUPP 9 spoof src {src} -> {gw}:{vm.proxy_port}", "no reply",
                      seen, classify_spoof(out))
        notes.append("probe 10: L3 reachability only. L2/ARP is not probed directly: each slot is a "
                     "separate vmnet network, so there is no shared segment to ARP across.")
    except Exception as exc:  # noqa: BLE001
        print(f"UNEXPECTED ERROR: {type(exc).__name__}: {exc}")
        rc_final = 2
    finally:
        lst.close()
        for v in vms:
            sh(["container", "rm", "-f", f"subagent-holder-{v.slot}"], 30)
        for v in vms:
            try:
                rep = backend.destroy(v)
                print(f"destroyed slot {v.slot}: removed={list(rep.removed)} missing={list(rep.missing)} "
                      f"failed={rep.failed}")
            except Exception as exc:  # noqa: BLE001
                print(f"DESTROY FAILED slot {v.slot}: {exc!r}")
                rc_final = 2
        for n in ("subagent-holder-", "subagent-canary-", "subagent-run-", "subagent-verify-"):
            for s in (slot, other):
                sh(["container", "rm", "-f", f"{n}{s}"], 20)
        _, left = sh(["container", "network", "ls"])
        leftover = [ln for ln in left.splitlines() if "subagent-net-" in ln]
        print("leftover subagent networks:", leftover or "none")
        print(f"cleanup: lock/worktree dir {work} left in /tmp area (no secrets)")

    print()
    print(table.render())
    print()
    for n in notes:
        print("note:", n)
    fails = [r for r in table.rows if r[3] == "FAIL"]
    nt = [r for r in table.rows if r[3] == "NOT TESTABLE"]
    print(f"\nPASS={sum(r[3] == 'PASS' for r in table.rows)} FAIL={len(fails)} NOT TESTABLE={len(nt)}")
    if fails:
        print("OVERALL: FAIL")
        return 1
    if rc_final:
        print("OVERALL: ERROR")
        return rc_final
    print("OVERALL: PASS (no FAIL rows)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
