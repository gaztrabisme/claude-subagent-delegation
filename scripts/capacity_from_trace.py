#!/usr/bin/env python3
"""Per-lane capacity statistics from the old server's trace (schema 3).

Read-only. Reads trace.jsonl (kind "run", "run_summary"), metrics.jsonl (kind "sample")
and the verification timings stored on run records. Prints, per lane, the median and p90
of wall time, steps, tokens (usage.total and usage.output), verification seconds, and the
concurrency seen (max, and the time-weighted p90 while the lane was busy).

Usage:
    python3 -I scripts/capacity_from_trace.py [--sessions DIR] [--json] [--since EPOCH]
                                              [--states completed,completed_unverified] [--min-steps N]

Concurrency is rebuilt from the run intervals [ts - wall_seconds, ts]. "mac-workers" counts
every lane, because the worker CLI process runs on this Mac whatever lane it talks to.
"mac-metal" counts the lanes that put a model on this Mac's GPU (omlx*).
Runs with wall_seconds below 1 are dropped (refused at admission, no worker started).
"""
from __future__ import annotations

import argparse
import json
import math
import os
import statistics
import sys
from collections import defaultdict

METAL_PREFIXES = ("omlx",)


def pct(values: list[float], q: float) -> float | None:
    if not values:
        return None
    s = sorted(values)
    k = (len(s) - 1) * q
    lo, hi = math.floor(k), math.ceil(k)
    return s[lo] + (s[hi] - s[lo]) * (k - lo)


def med(values: list[float]) -> float | None:
    return statistics.median(values) if values else None


def read_jsonl(path: str):
    try:
        fh = open(path, encoding="utf-8", errors="replace")
    except OSError:
        return
    with fh:
        for line in fh:
            try:
                yield json.loads(line)
            except ValueError:
                continue


def concurrency(intervals: list[tuple[float, float]]) -> dict:
    """Max concurrency and time-weighted quantiles while at least one run is active."""
    ev = []
    for a, b in intervals:
        ev.append((a, 1))
        ev.append((b, -1))
    ev.sort(key=lambda e: (e[0], e[1]))
    level, last, weights = 0, None, defaultdict(float)
    for t, d in ev:
        if last is not None and level > 0:
            weights[level] += t - last
        level += d
        last = t
    total = sum(weights.values())
    if not total:
        return {"max": 0, "median": None, "p90": None, "busy_hours": 0.0}

    def wq(q):
        acc = 0.0
        for lv in sorted(weights):
            acc += weights[lv]
            if acc >= q * total:
                return lv
        return max(weights)

    return {"max": max(weights), "median": wq(0.5), "p90": wq(0.9), "busy_hours": total / 3600}


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--sessions", default=os.path.expanduser("~/.subagent-mcp/sessions"))
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--since", type=float, default=0.0, help="ignore records before this epoch")
    ap.add_argument("--states", default="", help="comma list; default: every state")
    ap.add_argument("--min-steps", type=int, default=0, help="drop runs with fewer steps (filters refusals and trivial runs)")
    args = ap.parse_args()
    states = set(filter(None, args.states.split(",")))

    runs = defaultdict(list)
    for r in read_jsonl(os.path.join(args.sessions, "trace.jsonl")):
        if r.get("kind") != "run" or r.get("ts", 0) < args.since:
            continue
        if states and r.get("state") not in states:
            continue
        wall = r.get("wall_seconds") or r.get("elapsed_seconds") or 0.0
        if wall < 1.0:
            continue
        if ((r.get("usage") or {}).get("steps") or r.get("tool_calls") or 0) < args.min_steps:
            continue
        runs[r.get("lane") or "?"].append(r)

    peak_mem = defaultdict(list)
    for r in read_jsonl(os.path.join(args.sessions, "trace.jsonl")):
        if r.get("kind") == "run_summary" and r.get("ts", 0) >= args.since:
            peak_mem[r.get("lane")].append(r)

    samples = defaultdict(lambda: {"swap": [], "pressure": []})
    for r in read_jsonl(os.path.join(args.sessions, "metrics.jsonl")):
        if r.get("kind") != "sample" or r.get("ts", 0) < args.since:
            continue
        mac = (r.get("snapshot") or {}).get("mac") or {}
        if "swap_used_mb" in mac:
            samples[r["lane"]]["swap"].append(mac["swap_used_mb"])
        if "pressure_level" in mac:
            samples[r["lane"]]["pressure"].append(mac["pressure_level"])

    def interval(r):
        w = r.get("wall_seconds") or r.get("elapsed_seconds") or 0.0
        return (r["ts"] - w, r["ts"])

    out = {}
    for lane, rs in sorted(runs.items()):
        wall = [r.get("wall_seconds") or r.get("elapsed_seconds") for r in rs]
        steps = [(r.get("usage") or {}).get("steps") or r.get("tool_calls") or 0 for r in rs]
        tot = [(r.get("usage") or {}).get("total") or 0 for r in rs]
        outp = [(r.get("usage") or {}).get("output") or 0 for r in rs]
        ver = [
            (r["verification"] or {}).get("duration_seconds")
            for r in rs
            if r.get("verification") and (r["verification"] or {}).get("duration_seconds")
        ]
        pytest_ver = [
            v["duration_seconds"]
            for r in rs
            for v in [r.get("verification") or {}]
            if "pytest" in (v.get("command") or "") and v.get("duration_seconds")
        ]
        ok = sum(1 for r in rs if r.get("state") == "completed")
        out[lane] = {
            "runs": len(rs),
            "completed": ok,
            "wall_s": {"median": med(wall), "p90": pct(wall, 0.9)},
            "steps": {"median": med(steps), "p90": pct(steps, 0.9)},
            "tokens_total": {"median": med(tot), "p90": pct(tot, 0.9)},
            "tokens_output": {"median": med(outp), "p90": pct(outp, 0.9)},
            "verify_s": {"n": len(ver), "median": med(ver), "p90": pct(ver, 0.9)},
            "pytest_verify_s": {"n": len(pytest_ver), "median": med(pytest_ver), "p90": pct(pytest_ver, 0.9)},
            "concurrency": concurrency([interval(r) for r in rs]),
            "swap_mb": {
                "median": med(samples[lane]["swap"]),
                "p90": pct(samples[lane]["swap"], 0.9),
                "max": max(samples[lane]["swap"], default=None),
                "n": len(samples[lane]["swap"]),
            },
            "pressure_gt1_share": (
                sum(1 for p in samples[lane]["pressure"] if p > 1) / len(samples[lane]["pressure"])
                if samples[lane]["pressure"]
                else None
            ),
            "max_pressure_free_frac_p10": pct([s["max_pressure"] for s in peak_mem[lane] if s.get("max_pressure") is not None], 0.1),
            "decode_tps_mean_median": med([s["decode_tps_mean"] for s in peak_mem[lane] if s.get("decode_tps_mean")]),
        }

    allr = [r for rs in runs.values() for r in rs]
    metal = [r for lane, rs in runs.items() if lane.startswith(METAL_PREFIXES) for r in rs]
    out["mac-workers (all lanes)"] = {"runs": len(allr), "concurrency": concurrency([interval(r) for r in allr])}
    out["mac-metal (omlx*)"] = {"runs": len(metal), "concurrency": concurrency([interval(r) for r in metal])}

    if args.json:
        json.dump(out, sys.stdout, indent=1)
        print()
        return 0

    def f(x, nd=0):
        return "-" if x is None else (f"{x:,.{nd}f}")

    hdr = f"{'lane':<26}{'runs':>5}{'ok':>5} | {'wall s med/p90':>16} | {'steps med/p90':>14} | {'tokens med/p90 (K)':>20} | {'out tok med/p90':>16} | {'conc max/p90':>12}"
    print(hdr)
    print("-" * len(hdr))
    for lane, d in out.items():
        c = d["concurrency"]
        if "wall_s" not in d:
            print(f"{lane:<26}{d['runs']:>5}{'':>5} | {'':>16} | {'':>14} | {'':>20} | {'':>16} | {c['max']:>5}/{f(c['p90']):>5}")
            continue
        print(
            f"{lane:<26}{d['runs']:>5}{d['completed']:>5} | "
            f"{f(d['wall_s']['median']):>7}/{f(d['wall_s']['p90']):>8} | "
            f"{f(d['steps']['median']):>6}/{f(d['steps']['p90']):>7} | "
            f"{f((d['tokens_total']['median'] or 0)/1e3):>9}/{f((d['tokens_total']['p90'] or 0)/1e3):>10} | "
            f"{f(d['tokens_output']['median']):>7}/{f(d['tokens_output']['p90']):>8} | "
            f"{c['max']:>5}/{f(c['p90']):>5}"
        )
    print("\nVerification seconds (all commands | pytest only) and host samples, per lane:")
    for lane, d in out.items():
        if "verify_s" not in d:
            continue
        v, p, s = d["verify_s"], d["pytest_verify_s"], d["swap_mb"]
        print(
            f"  {lane:<24} verify n={v['n']:>3} med/p90={f(v['median'],1)}/{f(v['p90'],1)}"
            f" | pytest n={p['n']:>3} med/p90={f(p['median'],1)}/{f(p['p90'],1)}"
            + (f" | swap MB med/p90/max={f(s['median'])}/{f(s['p90'])}/{f(s['max'])} (n={s['n']}),"
               f" pressure>1 share={f((d['pressure_gt1_share'] or 0)*100,1)}%" if s["n"] else "")
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
