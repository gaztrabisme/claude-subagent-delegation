#!/usr/bin/env python3
"""Phase 2 of the v2 capacity model: a live, gated measurement. DO NOT RUN without the owner's go-ahead.

It does two things and nothing else:

  sampler   every --interval seconds (default 5) appends one JSON line to --out with
            host memory (vm_stat: wired, active, inactive, free, compressor; "used" in
            Activity Monitor terms = wired + compressor + app), `memory_pressure` free
            percent, kern.memorystatus_vm_pressure_level, swap used, disk free, thermal,
            oMLX /api/status (active, waiting, model memory) and per-class RSS from `ps`.
  runner    reads a plan file and runs its steps one after another. Each step is a set of
            shell commands started together (that is the step's concurrency). Before each
            step it checks the stop conditions against a fresh sample; while the step runs
            the sampler checks them every interval. On a breach it SIGTERMs the process
            groups it started (never any other process), waits 20 s, then SIGKILLs them,
            writes STOP.json next to --out and exits 3.

Plan file (JSON):
  {"steps": [{"name": "s1", "timeout_s": 600,
              "commands": [{"label": "omlx-job-a", "argv": ["..."], "cwd": "/abs/path"}]}]}
The commands are chosen by the person who runs this; the script starts no test suite,
worker or model itself. Without --execute it prints the plan and one sample and exits.

Stop conditions (all overridable; defaults match the owner rules in CAPACITY.md):
  pressure level >= 2 | free% < 27 (about 70 GB in use on 96 GB) | used_gb > 70
  | swap growth > 2048 MB over the first sample | disk free < 20 GB | thermal warning
  | a second test suite seen (more than one pytest process group) | omlx waiting > 0 for 3 samples.
Read-only toward the system: it reads oMLX /api/status with the key from
~/.omlx/settings.json (auth.api_key), sends it only in the Authorization header, never prints it,
and never calls /v1/models.

Usage:
  python3 -I scripts/capacity_phase2.py --plan plan.json --out run/samples.jsonl [--execute]
"""
from __future__ import annotations

import argparse
import json
import os
import re
import signal
import subprocess
import sys
import threading
import time
import urllib.request

GIB = 1024**3
CLASSES = [
    ("omlx_server", re.compile(r"omlx-server")),
    ("pytest", re.compile(r"pytest|py\.test")),
    ("container_vm", re.compile(r"container-runtime|container-core|krun|vmnet|Virtualization")),
    ("sandbox", re.compile(r"sandbox-exec")),
    ("worker_cli", re.compile(r"/claude\b|claude-code|codex|antigravity|\bdsh\b|deepseek|gemini")),
    ("uv_python", re.compile(r"\buv\b|python")),
    ("node", re.compile(r"\bnode\b")),
]


def run(argv, timeout=5):
    try:
        return subprocess.run(argv, capture_output=True, text=True, timeout=timeout).stdout
    except Exception:
        return ""


def omlx_status():
    try:
        key = json.load(open(os.path.expanduser("~/.omlx/settings.json")))["auth"]["api_key"]
        req = urllib.request.Request("http://127.0.0.1:8000/api/status", headers={"Authorization": f"Bearer {key}"})
        d = json.load(urllib.request.urlopen(req, timeout=3))
        return {k: d.get(k) for k in ("models_loaded", "active_requests", "waiting_requests", "model_memory_used")}
    except Exception as e:  # never raise, never echo the key
        return {"error": type(e).__name__}


def sample(started_pgids: set[int]) -> dict:
    vm = run(["vm_stat"])
    page = int(re.search(r"page size of (\d+)", vm).group(1)) if "page size" in vm else 16384

    def pages(name):
        m = re.search(rf"{name}:\s+(\d+)", vm)
        return int(m.group(1)) * page / GIB if m else 0.0

    wired, active, inactive, free = pages("Pages wired down"), pages("Pages active"), pages("Pages inactive"), pages("Pages free")
    comp = pages("Pages occupied by compressor")
    internal = int(run(["sysctl", "-n", "vm.page_pageable_internal_count"]).strip() or 0) * page / GIB
    purg = pages("Pages purgeable")
    mp = run(["memory_pressure", "-Q"])
    m = re.search(r"free percentage:\s*(\d+)", mp)
    swap = re.search(r"used = ([\d.]+)M", run(["sysctl", "vm.swapusage"]))
    lvl = run(["sysctl", "-n", "kern.memorystatus_vm_pressure_level"]).strip()
    df = run(["df", "-k", "/"]).splitlines()[-1].split()
    therm = run(["pmset", "-g", "therm"])
    ps = run(["ps", "-axo", "pid=,pgid=,rss=,command="]).splitlines()
    classes, suites = {}, set()
    for line in ps:
        parts = line.split(None, 3)
        if len(parts) < 4:
            continue
        pid, pgid, rss, cmd = int(parts[0]), int(parts[1]), int(parts[2]), parts[3]
        for name, rx in CLASSES:
            if rx.search(cmd):
                c = classes.setdefault(name, {"n": 0, "rss_mb": 0.0})
                c["n"] += 1
                c["rss_mb"] += rss / 1024
                if name == "pytest" and "python" in cmd:
                    suites.add(pgid)
                break
    started = {"n": 0, "rss_mb": 0.0}
    for line in ps:
        parts = line.split(None, 3)
        if len(parts) >= 3 and parts[1].isdigit() and int(parts[1]) in started_pgids:
            started["n"] += 1
            started["rss_mb"] += int(parts[2]) / 1024
    return {
        "ts": time.time(),
        "mem_gb": {"wired": wired, "active": active, "inactive": inactive, "free": free, "compressor": comp,
                   "used_am": wired + comp + max(internal - purg, 0)},
        "free_pct": int(m.group(1)) if m else None,
        "pressure_level": int(lvl) if lvl.isdigit() else None,
        "swap_mb": float(swap.group(1)) if swap else None,
        "disk_free_gb": int(df[3]) / 1024**2 if len(df) > 3 else None,
        "thermal_warn": "No thermal warning" not in therm and "warning level" in therm.lower() and not re.search(r"warning level\s*=\s*0", therm),
        "omlx": omlx_status(),
        "classes": classes,
        "suite_groups": len(suites),
        "started": started,
    }


class Gate:
    def __init__(self, args):
        self.a = args
        self.swap0 = None
        self.wait_run = 0

    def check(self, s: dict) -> str | None:
        a = self.a
        if self.swap0 is None and s["swap_mb"] is not None:
            self.swap0 = s["swap_mb"]
        if s["pressure_level"] and s["pressure_level"] >= 2:
            return f"pressure level {s['pressure_level']}"
        if s["free_pct"] is not None and s["free_pct"] < a.min_free_pct:
            return f"free {s['free_pct']}% < {a.min_free_pct}%"
        if s["mem_gb"]["used_am"] > a.max_used_gb:
            return f"used {s['mem_gb']['used_am']:.1f} GB > {a.max_used_gb}"
        if s["swap_mb"] is not None and self.swap0 is not None and s["swap_mb"] - self.swap0 > a.max_swap_growth_mb:
            return f"swap grew {s['swap_mb'] - self.swap0:.0f} MB"
        if s["disk_free_gb"] is not None and s["disk_free_gb"] < a.min_disk_gb:
            return f"disk free {s['disk_free_gb']:.1f} GB"
        if s["thermal_warn"]:
            return "thermal warning"
        if s["suite_groups"] > 1:
            return f"{s['suite_groups']} test suites at once"
        w = (s["omlx"] or {}).get("waiting_requests") or 0
        self.wait_run = self.wait_run + 1 if w > 0 else 0
        if self.wait_run >= 3:
            return "oMLX queue non-empty for 3 samples"
        return None


def kill_groups(pgids, out_dir, reason):
    for sig, wait in ((signal.SIGTERM, 20), (signal.SIGKILL, 0)):
        for g in pgids:
            try:
                os.killpg(g, sig)
            except ProcessLookupError:
                pass
        t = time.time() + wait
        while wait and time.time() < t and any(_alive(g) for g in pgids):
            time.sleep(1)
    with open(os.path.join(out_dir, "STOP.json"), "w") as fh:
        json.dump({"reason": reason, "ts": time.time()}, fh)


def _alive(g):
    try:
        os.killpg(g, 0)
        return True
    except ProcessLookupError:
        return False


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--plan", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--interval", type=float, default=5.0)
    ap.add_argument("--min-free-pct", type=int, default=27)
    ap.add_argument("--max-used-gb", type=float, default=70.0)
    ap.add_argument("--max-swap-growth-mb", type=float, default=2048)
    ap.add_argument("--min-disk-gb", type=float, default=20)
    ap.add_argument("--execute", action="store_true", help="without it: print plan and one sample, start nothing")
    args = ap.parse_args()
    plan = json.load(open(args.plan))
    out_dir = os.path.dirname(os.path.abspath(args.out))
    os.makedirs(out_dir, exist_ok=True)
    pgids: set[int] = set()
    gate = Gate(args)

    if not args.execute:
        print(json.dumps(plan, indent=1))
        print(json.dumps(sample(pgids), indent=1))
        return 0

    stop = threading.Event()
    reason: list[str] = []
    mark = {"step": None}
    fh = open(args.out, "a", buffering=1)

    def loop():
        while not stop.is_set():
            s = sample(pgids)
            s["step"] = mark["step"]
            fh.write(json.dumps(s) + "\n")
            r = gate.check(s)
            if r:
                reason.append(r)
                stop.set()
                return
            stop.wait(args.interval)

    t = threading.Thread(target=loop, daemon=True)
    # Pre-flight: one sample must pass the gate before anything starts.
    s0 = sample(pgids)
    fh.write(json.dumps({**s0, "step": "preflight"}) + "\n")
    r0 = gate.check(s0)
    if r0:
        print("refused to start:", r0)
        return 3
    t.start()
    procs = []
    for step in plan["steps"]:
        if stop.is_set():
            break
        mark["step"] = step["name"]
        procs = []
        for c in step["commands"]:
            p = subprocess.Popen(c["argv"], cwd=c.get("cwd"), start_new_session=True,
                                 stdout=open(os.path.join(out_dir, f"{step['name']}-{c['label']}.log"), "w"),
                                 stderr=subprocess.STDOUT)
            pgids.add(p.pid)
            procs.append((c["label"], p, time.time()))
            fh.write(json.dumps({"event": "start", "step": step["name"], "label": c["label"], "pid": p.pid, "ts": time.time()}) + "\n")
        deadline = time.time() + step.get("timeout_s", 900)
        while any(p.poll() is None for _, p, _ in procs) and not stop.is_set():
            if time.time() > deadline:
                reason.append(f"step {step['name']} timeout")
                stop.set()
            time.sleep(1)
        for label, p, t0 in procs:
            fh.write(json.dumps({"event": "end", "step": step["name"], "label": label, "rc": p.poll(),
                                 "wall_s": time.time() - t0, "ts": time.time()}) + "\n")
    stop.set()
    if reason:
        kill_groups(pgids, out_dir, reason[0])
        print("STOPPED:", reason[0])
        return 3
    print("plan finished; samples in", args.out)
    return 0


if __name__ == "__main__":
    sys.exit(main())
