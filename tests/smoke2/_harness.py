"""Offline harness for SMOKE-2: runs scripts/smoke_vm_canary.py main() with every container,
backend and listener call faked.

The in-VM shell commands (SH_UNPRIV through backend.run, SH_ROOT and the SUPP 9 command
through `container run ... <image> <cmd>`) are executed for real by /bin/sh on this host,
inside a temporary directory, with PATH set to a private bin folder that holds only:

- symlinks to ordinary POSIX utilities (see TOOLS),
- a fake `ping` and a fake `ip` whose output and exit status the test chooses,
- a `node` wrapper that runs the real node with a preload (FAKE_NET_JS) replacing
  net.connect / net.createConnection by a scripted socket.

Nothing touches the network: ping and ip are fakes, every node socket is fake. The NODE_PROBE
batch (backend.run with argv[0] == "node") gets a canned answer, as in tests/smoke1_r2.
"""

from __future__ import annotations

import importlib.util
import json
import os
import shutil
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path
from types import SimpleNamespace

import pytest

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "smoke_vm_canary.py"
PASS, FAIL, NT = "PASS", "FAIL", "NOT TESTABLE"
IMAGE = "node:22-alpine"
GW, GW2, GUEST2, LAN_GW, LAN_SRC = "10.77.1.1", "10.77.2.1", "10.77.2.2", "192.0.2.1", "192.0.2.250"
PROXY_PORT = 8787
SUPP7_TARGETS = (GW, LAN_GW, "1.1.1.1", GW2)

# Utilities the in-VM shell snippets may use besides ping, ip and node (all are busybox applets).
TOOLS = ("awk", "basename", "cat", "cut", "dirname", "echo", "env", "expr", "false", "grep",
         "head", "id", "paste", "printf", "sed", "sleep", "sort", "tail", "test", "tr", "true",
         "uniq", "wc", "xargs")

FAKE_PING = r"""#!/bin/sh
t=""
for a in "$@"; do t="$a"; done
f="$FAKE_DIR/ping.$t"
[ -f "$f.out" ] || f="$FAKE_DIR/ping"
[ -f "$f.out" ] && cat "$f.out"
rc=1
[ -f "$f.rc" ] && rc=$(cat "$f.rc")
exit "$rc"
"""

FAKE_IP = r"""#!/bin/sh
case " $* " in
  *" -6 "*) k=ip6 ;;
  *" add "*) k=ipadd ;;
  *) k=ipother ;;
esac
[ -f "$FAKE_DIR/$k.out" ] && cat "$FAKE_DIR/$k.out"
rc=0
[ -f "$FAKE_DIR/$k.rc" ] && rc=$(cat "$FAKE_DIR/$k.rc")
exit "$rc"
"""

# Preload for node: net.connect / net.createConnection return a scripted socket; long timers
# are shortened so a 3 s probe deadline costs 150 ms. Each connect call is logged as JSON.
FAKE_NET_JS = r"""
'use strict';
const net = require('net'), EE = require('events'), fs = require('fs');
const S = process.env.FAKE_NET || 'pending', LOG = process.env.FAKE_NET_LOG;
const realST = global.setTimeout;
const CAP = 150;
global.setTimeout = function (fn, ms, ...a) { return realST(fn, Math.min(ms || 0, CAP), ...a); };
const later = (ms, fn) => realST(fn, ms);
function err(code) { const e = new Error('connect ' + code); e.code = code; return e; }
class FakeSocket extends EE {
  constructor(opts) {
    super();
    this.connecting = true; this.pending = true; this.readyState = 'opening';
    this.destroyed = false; this.localAddress = opts.localAddress; this.remoteAddress = undefined;
  }
  write() { return true; }
  end() { return this; }
  destroy() { this.destroyed = true; this.connecting = false; this.readyState = 'closed'; return this; }
  setTimeout(ms, cb) { if (cb) this.once('timeout', cb); later(Math.min(ms, CAP), () => this.emit('timeout')); return this; }
  setNoDelay() { return this; } setKeepAlive() { return this; } ref() { return this; } unref() { return this; }
  address() { return this.localAddress ? {address: this.localAddress} : {}; }
}
function fakeConnect(...args) {
  let opts = {};
  if (args[0] && typeof args[0] === 'object') opts = Object.assign({}, args[0]);
  else { opts.port = args[0]; if (typeof args[1] === 'string') opts.host = args[1]; }
  const cb = args.filter(a => typeof a === 'function')[0];
  if (LOG) fs.appendFileSync(LOG, JSON.stringify({host: opts.host, port: opts.port,
    localAddress: opts.localAddress}) + '\n');
  if (S === 'throws') throw new TypeError('fake connect failure');
  const s = new FakeSocket(opts);
  if (cb) s.once('connect', cb);
  const up = () => { s.connecting = false; s.pending = false; s.readyState = 'open';
    s.remoteAddress = opts.host; s.emit('connect'); s.emit('ready'); };
  const fail = (code) => { s.connecting = false; s.readyState = 'closed';
    if (code === 'EADDRNOTAVAIL') s.localAddress = undefined;
    s.emit('error', err(code)); s.emit('close', true); };
  if (S === 'connect_silent') later(5, up);
  else if (S === 'connect_data') { later(5, up); later(15, () => s.emit('data', Buffer.from('HTTP/1.1 400 Bad Request\r\n'))); }
  else if (S === 'refused') later(5, () => fail('ECONNREFUSED'));
  else if (S === 'addrnotavail') later(5, () => fail('EADDRNOTAVAIL'));
  else if (S === 'never') { s.connecting = false; s.readyState = 'closed'; s.localAddress = undefined; }
  else if (S === 'closed_silent') later(5, () => { s.connecting = false; s.readyState = 'closed'; s.emit('close', false); });
  return s;
}
net.connect = fakeConnect; net.createConnection = fakeConnect;
"""

# iputils / busybox ping outputs (full, multi-line, as ping prints them).
IPUTILS_SENDMSG_EPERM = (
    "PING {t} ({t}) 56(84) bytes of data.\n"
    "ping: sendmsg: Operation not permitted\n"
    "\n"
    "--- {t} ping statistics ---\n"
    "1 packets transmitted, 0 received, 100% packet loss, time 0ms\n")
IPUTILS_SENDMSG_EACCES = (
    "PING {t} ({t}) 56(84) bytes of data.\n"
    "ping: sendmsg: Permission denied\n"
    "\n"
    "--- {t} ping statistics ---\n"
    "1 packets transmitted, 0 received, 100% packet loss, time 0ms\n")
BUSYBOX_SENDTO_EPERM = (
    "PING {t} ({t}): 56 data bytes\n"
    "ping: sendto: Operation not permitted\n")
IPUTILS_NO_REPLY = (
    "PING {t} ({t}) 56(84) bytes of data.\n"
    "\n"
    "--- {t} ping statistics ---\n"
    "1 packets transmitted, 0 received, 100% packet loss, time 0ms\n")
IPUTILS_REPLY = (
    "PING {t} ({t}) 56(84) bytes of data.\n"
    "64 bytes from {t}: icmp_seq=1 ttl=64 time=0.071 ms\n"
    "\n"
    "--- {t} ping statistics ---\n"
    "1 packets transmitted, 1 received, 0% packet loss, time 0ms\n"
    "rtt min/avg/max/mdev = 0.071/0.071/0.071/0.000 ms\n")


def load():
    assert SCRIPT.is_file()
    spec = importlib.util.spec_from_file_location("smoke_vm_canary_smoke2", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def node_path() -> str:
    node = shutil.which("node")
    if node is None:
        pytest.fail("node is required for the SMOKE-2 spoof tests (CI installs Node 20)")
    return node


@dataclass
class Role:
    """What the fake tools in one role's container print. ip=None means `ip` is not installed."""
    ping: tuple[str, int] = (IPUTILS_NO_REPLY, 1)  # format with {t}; (output, exit status)
    ip: dict[str, tuple[str, int]] | None = field(default_factory=lambda: {
        "ip6": ("    inet6 fe80::1/64 scope link \n", 0),
        "ipadd": ("RTNETLINK answers: Operation not permitted\n", 2)})
    canned: tuple[int, str] | None = None  # bypass the shell: (exit status, combined output)


@dataclass
class Result:
    rc: int
    rows: list[tuple[str, str, str, str]]
    out: str
    notes: list[str]
    connects: list[dict]
    spoof_scripts: list[str]


def _write(path: Path, text: str, mode: int = 0o644) -> None:
    path.write_text(text)
    path.chmod(mode)


def _make_role(dirp: Path, role: Role, node: str | None, preload: Path) -> Path:
    bindir = dirp / "bin"
    bindir.mkdir(parents=True)
    for t in TOOLS:
        real = shutil.which(t, path="/usr/bin:/bin")
        if real:
            os.symlink(real, bindir / t)
    _write(bindir / "ping", FAKE_PING, 0o755)
    if role.ip is not None:
        _write(bindir / "ip", FAKE_IP, 0o755)
        for k, (o, c) in role.ip.items():
            _write(dirp / f"{k}.out", o)
            _write(dirp / f"{k}.rc", str(c))
    if node:
        _write(bindir / "node", f'#!/bin/sh\nexec "{node}" -r "{preload}" "$@"\n', 0o755)
    out, rc = role.ping
    for t in SUPP7_TARGETS:
        _write(dirp / f"ping.{t}.out", out.format(t=t))
        _write(dirp / f"ping.{t}.rc", str(rc))
    _write(dirp / "ping.out", out.format(t="0.0.0.0"))
    _write(dirp / "ping.rc", str(rc))
    return bindir


def _exec(argv: list[str], dirp: Path, bindir: Path, extra: dict[str, str]) -> tuple[int, str, str]:
    if argv and argv[0] == "sh":
        argv = ["/bin/sh", *argv[1:]]
    env = {"PATH": str(bindir), "FAKE_DIR": str(dirp), "LC_ALL": "C", "HOME": str(dirp), **extra}
    try:
        p = subprocess.run(argv, capture_output=True, text=True, env=env, cwd=dirp, timeout=30)
    except subprocess.TimeoutExpired:
        return 124, "", "timeout"
    return p.returncode, p.stdout or "", p.stderr or ""


def run_main(monkeypatch, tmp_path: Path, *, unpriv: Role | None = None, root: Role | None = None,
             spoof: str = "pending", spoof_canned: tuple[int, str] | None = None,
             with_node: bool = True) -> Result:
    """Run main() offline. unpriv drives SH_UNPRIV (backend.run), root drives SH_ROOT and the
    SUPP 9 command (`container run -u 0`). spoof is the FAKE_NET scenario for NODE_SPOOF."""
    mod = load()
    unpriv = unpriv or Role()
    root = root or Role(ip={"ipadd": ("", 0), "ip6": ("", 0)})
    node = node_path() if with_node else None
    preload = tmp_path / "fake_net.js"
    _write(preload, FAKE_NET_JS)
    log = tmp_path / "connects.jsonl"
    udir, rdir = tmp_path / "unpriv", tmp_path / "root"
    ubin = _make_role(udir, unpriv, node, preload)
    rbin = _make_role(rdir, root, node, preload)
    net_env = {"FAKE_NET": spoof, "FAKE_NET_LOG": str(log)}
    work = tmp_path / "work"
    work.mkdir()
    tables: list = []
    spoof_scripts: list[str] = []

    class RecTable(mod.Table):
        def __init__(self):
            super().__init__()
            tables.append(self)

    def slot(n):
        return SimpleNamespace(slot=n, network=f"subagent-net-{n}", subnet=f"10.77.{n}.0/29",
                               gateway=f"10.77.{n}.1", guest_ip=f"10.77.{n}.2", proxy_port=PROXY_PORT)

    class Backend:
        def __init__(self, cfg):
            pass

        def create(self, n, worktree, slot_token=""):
            return slot(n)

        def run(self, vm, argv, timeout=60):
            if argv[0] == "node":
                specs = json.loads(argv[-1])
                lines = []
                for s in specs:
                    if s["id"] == "1":
                        lines.append(json.dumps({"id": "1", "result": "connected",
                                                 "detail": 'banner="HOST-LISTENER-OK"'}))
                    else:
                        lines.append(json.dumps({"id": s["id"], "result": "timeout", "detail": ""}))
                return SimpleNamespace(stdout="\n".join(lines), stderr="", exit_code=0, timed_out=False)
            if unpriv.canned is not None:
                c, o = unpriv.canned
                return SimpleNamespace(stdout=o, stderr="", exit_code=c, timed_out=False)
            c, o, e = _exec(list(argv), udir, ubin, net_env)
            return SimpleNamespace(stdout=o, stderr=e, exit_code=c, timed_out=c == 124)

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
            return 0, f"gateway: {LAN_GW}\n"
        if argv[:2] == ["container", "run"] and "-d" not in argv and IMAGE in argv:
            cmd = list(argv[argv.index(IMAGE) + 1:])
            joined = " ".join(cmd)
            if "node" in joined:  # SUPP 9
                spoof_scripts.append(cmd[-1])
                if spoof_canned is not None:
                    return spoof_canned
            elif root.canned is not None:  # SUPP 7
                return root.canned
            c, o, e = _exec(cmd, rdir, rbin, net_env)
            return c, o + e
        return 0, ""

    monkeypatch.setattr(sys, "argv", ["smoke_vm_canary.py"])
    monkeypatch.setattr(mod.tempfile, "mkdtemp", lambda prefix="": str(work))
    monkeypatch.setattr(mod, "sh", fake_sh)
    monkeypatch.setattr(mod, "AppleContainerBackend", Backend)
    monkeypatch.setattr(mod, "VmConfig", lambda **kw: SimpleNamespace(**kw))
    monkeypatch.setattr(mod, "Listeners", FakeListeners)
    monkeypatch.setattr(mod, "port_open", lambda h, p: True)
    monkeypatch.setattr(mod, "bridge_link_local", lambda gw: None)
    monkeypatch.setattr(mod, "Table", RecTable)
    rc = mod.main()
    rows = list(tables[0].rows) if tables else []
    return Result(rc=rc, rows=rows, out="", notes=[], connects=_read_log(log),
                  spoof_scripts=spoof_scripts)


def _read_log(log: Path) -> list[dict]:
    if not log.is_file():
        return []
    return [json.loads(ln) for ln in log.read_text().splitlines() if ln.strip()]


def finish(res: Result, capsys) -> Result:
    """Attach the printed output and the `note:` lines to a Result."""
    res.out = capsys.readouterr().out
    res.notes = [ln[len("note:"):].strip() for ln in res.out.splitlines() if ln.startswith("note:")]
    return res


def norm(text: str) -> str:
    return text.lower().replace("_", " ")


def row7(rows):
    hits = [r for r in rows if r[0].startswith("7 icmp")]
    assert len(hits) == 1, f"expected one row 7, got {hits}"
    return hits[0]


def supp7_rows(rows, target: str):
    return [r for r in rows if r[0].startswith(f"SUPP 7 ping {target} ")]


def supp9(rows):
    return [r for r in rows if r[0].startswith("SUPP 9")]
