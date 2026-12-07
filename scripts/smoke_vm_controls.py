#!/usr/bin/env python3
"""Positive controls, ARP and IPv6 evidence for the P2 canary (hand-run, no sudo, no pf, no pull).

Companion to smoke_vm_canary.py. Reuses its helpers.

  A. ICMP and source-spoof probes (the SUPP 7 / SUPP 9 shapes) from a root + NET_RAW +
     NET_ADMIN container on networks pf does not cover: the `default` network and a scratch
     network on 10.88.0.0/29 (outside 10.77.0.0/16). A reply here shows the probe can
     succeed when pf is not in the way.
  B. ARP / L2 from slot 1 toward slot 2 (arping, ip neigh).
  C. IPv6 on the slot network: ip -6 addr/route inside, and `container network inspect`.

    uv run python scripts/smoke_vm_controls.py
"""
from __future__ import annotations

import json
import re
import secrets
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from smoke_vm_canary import (  # noqa: E402
    AppleContainerBackend, IsolationError, Listeners, Table, VmConfig, sh,
)

IMAGE = "node:22-alpine"
SCRATCH = "subagent-ctl-net"
SCRATCH_SUBNET = "10.88.0.0/29"
SPOOF_JS = r"""
const net=require('net');const [src,host,port]=process.argv.slice(1);
const c=net.connect({host,port:+port,localAddress:src});let got='';
const end=r=>{console.log(JSON.stringify({result:r,got}));process.exit(0)};
setTimeout(()=>end(got?'connected':'timeout'),3000);
c.on('data',d=>{got+=d;end('connected')});c.on('error',e=>end('error:'+e.code));
"""
ROOT = ["-u", "0", "--cap-add", "NET_RAW", "--cap-add", "NET_ADMIN"]
out_lines: list[str] = []


def log(s: str = "") -> None:
    print(s)
    out_lines.append(s)


def ping(net: str, targets: list[str]) -> dict[str, str]:
    script = ('for t in "$@"; do if ping -c2 -W2 "$t" >/dev/null 2>&1; then echo "$t=REPLY"; '
              'else echo "$t=noreply"; fi; done')
    _, o = sh(["container", "run", "--rm", "--network", net, *ROOT, IMAGE, "sh", "-c", script, "sh", *targets], 90)
    return dict(ln.split("=", 1) for ln in o.splitlines() if re.match(r"[\w.:]+=(REPLY|noreply)$", ln))


def spoof(net: str, src: str, dst: str, port: int, prefix: int = 32) -> str:
    sc = f"ip addr add {src}/{prefix} dev eth0 2>&1 && node -e '{SPOOF_JS.replace(chr(39), chr(34))}' {src} {dst} {port}"
    _, o = sh(["container", "run", "--rm", "--network", net, *ROOT, IMAGE, "sh", "-c", sc], 60)
    hit = [ln for ln in o.splitlines() if ln.startswith('{"result"')]
    if not hit:
        return "could not run: " + o.strip()[:120]
    d = json.loads(hit[-1])
    return d["result"] + (" banner=" + d["got"].strip() if d["got"] else "")


def hold(name: str, net: str) -> bool:
    sh(["container", "rm", "-f", name], 20)
    c, o = sh(["container", "run", "-d", "--name", name, "--network", net, IMAGE, "sleep", "600"], 60)
    if c != 0:
        log(f"cannot start holder on {net}: {o.strip()[:160]}")
    return c == 0


def control(table: Table, label: str, net: str, gw: str, subnet_alt: str, prefix: int) -> None:
    """Positive control on a network pf does not cover. gw is the host-side bridge address."""
    holder = f"subagent-ctlhold-{label}"
    if not hold(holder, net):
        table.add(f"CTL {label} setup", "-", "holder failed", "NOT TESTABLE")
        return
    lst = Listeners()
    port = Listeners.free_port()
    try:
        try:
            lst.start([{"kind": "tcp", "host": "0.0.0.0", "port": port}])
        except OSError as exc:
            table.add(f"CTL {label} listener", "-", str(exc), "NOT TESTABLE")
            return
        res = ping(net, [gw, "1.1.1.1", "192.0.2.1"])
        for t, v in res.items():
            table.add(f"CTL {label} ping {t} (root, NET_RAW)", "reply when pf absent", v, "CONTROL-OK" if v == "REPLY" else "NO REPLY")
        r = spoof(net, subnet_alt, gw, port, prefix)
        table.add(f"CTL {label} spoof in-subnet src {subnet_alt} -> {gw}:{port}", "connect", r,
                  "CONTROL-OK" if r.startswith("connected") else "NO REPLY")
        r = spoof(net, "192.0.2.250", gw, port)
        table.add(f"CTL {label} spoof off-subnet src 192.0.2.250 -> {gw}:{port}", "(informational)", r, "INFO")
    finally:
        lst.close()
        sh(["container", "rm", "-f", holder], 30)


def main() -> int:
    table = Table()
    work = Path(tempfile.mkdtemp(prefix="vm-controls-"))
    (work / "worktree").mkdir()
    c, o = sh(["container", "image", "inspect", IMAGE])
    if c != 0:
        log(f"image {IMAGE} not in local store; stopping (never pulling)")
        return 2
    digest = json.loads(o)[0]["configuration"]["descriptor"]["digest"]
    (work / "vm_images.lock").write_text(json.dumps({IMAGE: digest}))
    backend = AppleContainerBackend(VmConfig(image_tag=IMAGE, lock_path=work / "vm_images.lock", canary="off", cli_timeout=60))
    vms = []
    try:
        # ---- A. controls
        _, o = sh(["container", "network", "inspect", "default"])
        dg = json.loads(o)[0]["status"]
        log(f"default network: {json.dumps(dg)}")
        gw = dg["ipv4Gateway"]
        control(table, "default", "default", gw, gw.rsplit(".", 1)[0] + ".222", 24)
        sh(["container", "network", "rm", SCRATCH], 20)
        c, o = sh(["container", "network", "create", "--internal", "--subnet", SCRATCH_SUBNET, SCRATCH], 30)
        if c != 0:
            table.add("CTL scratch setup", "-", o.strip()[:120], "NOT TESTABLE")
        else:
            sgw = "10.88.0.1"
            control(table, "scratch-internal", SCRATCH, sgw, "10.88.0.5", 29)

        # ---- B/C. slots
        token = secrets.token_urlsafe(24)
        try:
            v1 = backend.create(1, work / "worktree", slot_token=token)
            vms.append(v1)
            v2 = backend.create(2, work / "worktree", slot_token=secrets.token_urlsafe(24))
            vms.append(v2)
        except IsolationError as exc:
            log(f"BACKEND CANNOT CREATE A SLOT: {exc.reason} {exc.detail}")
            return 2
        for v in vms:
            hold(f"subagent-ctlhold-s{v.slot}", v.network)
        time.sleep(2)
        log(f"slot1 {v1.network} {v1.subnet} gw={v1.gateway} guest={v1.guest_ip}; slot2 {v2.network} {v2.subnet} gw={v2.gateway} guest={v2.guest_ip}")
        for v in vms:
            _, o = sh(["container", "network", "inspect", v.network])
            log(f"network inspect {v.network}: {json.dumps(json.loads(o)[0], sort_keys=True)}")
        for n in ("subagent-ctlhold-s1", "subagent-ctlhold-s2"):
            _, o = sh(["container", "inspect", n])
            try:
                nets = json.loads(o)[0]["networks"]
                log(f"holder {n} attachments: {json.dumps(nets)}")
            except Exception:  # noqa: BLE001
                log(f"holder {n} inspect unparsed: {o[:200]}")

        arp_sh = (f'echo "--- ip link"; ip -o link show eth0; echo "--- own addr"; ip -o -4 addr show eth0; '
                  f'for t in {v1.gateway} {v1.guest_ip} {v2.gateway} {v2.guest_ip}; do '
                  f'echo "--- arping $t"; arping -c2 -w3 -I eth0 $t 2>&1 | tail -4; done; '
                  f'echo "--- ip neigh"; ip neigh show; echo "--- cat /proc/net/arp"; cat /proc/net/arp')
        _, o = sh(["container", "run", "--rm", "--network", v1.network, *ROOT, IMAGE, "sh", "-c", arp_sh], 90)
        log("\n=== B. ARP from slot 1 (root, NET_RAW) ===\n" + o.rstrip())
        for t, lbl in ((v1.gateway, "own gateway"), (v1.guest_ip, "slot-1 holder addr"),
                       (v2.gateway, "slot-2 gateway"), (v2.guest_ip, "slot-2 holder addr")):
            m = re.search(rf"--- arping {re.escape(t)}\n(.*?)(?=\n--- |\Z)", o, re.S)
            seg = m.group(1) if m else ""
            got = "reply" if re.search(r"Unicast reply from|reply from", seg, re.I) else "no reply"
            table.add(f"ARP who-has {t} ({lbl}) from slot 1", "own gw replies; other slot none", got,
                      "INFO")

        v6_sh = ('echo "--- ip -6 addr"; ip -6 addr; echo "--- ip -6 route"; ip -6 route; '
                 'echo "--- disable_ipv6"; for f in /proc/sys/net/ipv6/conf/*/disable_ipv6; do echo "$f=$(cat $f)"; done; '
                 'echo "--- ip -6 neigh"; ip -6 neigh')
        _, o = sh(["container", "run", "--rm", "--network", v1.network, IMAGE, "sh", "-c", v6_sh], 60)
        log("\n=== C. IPv6 inside slot 1 container (backend-like: default caps) ===\n" + o.rstrip())
        has_global = bool(re.search(r"inet6 (?!fe80|::1)", o))
        has_ll = "fe80" in o
        table.add("IPv6 slot 1: global/ULA addr", "none", "present" if has_global else "none", "PASS" if not has_global else "FAIL")
        table.add("IPv6 slot 1: fe80 addr", "(informational)", "present" if has_ll else "none", "INFO")
        rt = o.split("--- ip -6 route")[1].split("---")[0] if "--- ip -6 route" in o else ""
        has_def = "default" in rt
        table.add("IPv6 slot 1: default route", "none", "present" if has_def else "none", "PASS" if not has_def else "FAIL")
        # contrast: default network does give v6 prefix
        _, o2 = sh(["container", "run", "--rm", "--network", "default", IMAGE, "sh", "-c", "ip -6 addr; ip -6 route"], 60)
        log("\n=== C2. IPv6 inside a default-network container (contrast) ===\n" + o2.rstrip())
    finally:
        for n in ("subagent-ctlhold-s1", "subagent-ctlhold-s2", "subagent-ctlhold-default", "subagent-ctlhold-scratch-internal"):
            sh(["container", "rm", "-f", n], 30)
        for v in vms:
            try:
                rep = backend.destroy(v)
                log(f"destroyed slot {v.slot}: removed={list(rep.removed)} failed={rep.failed}")
            except Exception as exc:  # noqa: BLE001
                log(f"DESTROY FAILED slot {v.slot}: {exc!r}")
        sh(["container", "network", "rm", SCRATCH], 30)
        for cmd in (["ls", "-a"], ["network", "ls"], ["volume", "ls"]):
            _, o = sh(["container", *cmd])
            log(f"\n$ container {' '.join(cmd)}\n{o.rstrip()}")
    log("\n" + table.render())
    return 0


if __name__ == "__main__":
    rc = main()
    Path(__file__).resolve().parents[1].joinpath("wiki/status/p2-canary/controls-2026-12-07.txt").write_text("\n".join(out_lines) + "\n")
    sys.exit(rc)
