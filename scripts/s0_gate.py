#!/usr/bin/env python3
"""S0 exit gate (END-STATE section 9, stage S0; metrics per EVAL-FRAMEWORK).

Usage: python3 scripts/s0_gate.py [--json]

Rows, one line each; exit 0 only when every row is PASS. A row whose input
does not exist yet prints NOT_MEASURED and counts as a failure.

  REPLAY  replays of G18, L18, L20, G8, G13, G17 give the right status 6/6
          (tests/s0_gate/test_replays.py, run with pytest, one test per case)
  C3      status honesty: stratified sample (>= 5 per status seen, >= 30 random),
          second reader outside the builder's family; one-sided 95% upper bound
          on the mislabel rate <= 10% and Cohen's kappa >= 0.80
          (wiki/status/s0/c3-sample.jsonl)
  C1      baseline: absolute coordinator tokens per accepted task with a 95%
          bootstrap interval, >= 10 accepted tasks; NOT_MEASURED while BY2 fails
          (wiki/status/s0/c1-tasks.jsonl)
  G12     census clean: AU1, RK1, RV1 all zero (`subagent census --json`)
  BY2     metered spend within 10% of each vendor's own meter
          (wiki/status/s0/by2.json)

Reads only engine records, owner-entered meter readings and second-reader
verdicts; never a worker-written file (EV1).
"""
from __future__ import annotations

import json
import math
import random
import subprocess
import sys
import tempfile
import xml.etree.ElementTree as ET
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
S0 = ROOT / "wiki" / "status" / "s0"
REPLAYS = {
    "G18": "NO_EDIT",
    "L18": "VERIFY_MISCONFIGURED",
    "L20": "VERIFY_MISCONFIGURED",
    "G8": "ACCEPTED",
    "G13": "VERIFY_MISCONFIGURED",
    "G17": "LANE_DEGRADED",
}
REPLAY_FILE = ROOT / "tests" / "s0_gate" / "test_replays.py"
# The closed status set (subagent.statuses.EndStatus; tests/s0_gate pins the match).
STATUSES = frozenset({
    "ACCEPTED", "REJECTED_ORACLE", "NO_EDIT", "STEP_CAP", "BUDGET_CAP", "TIME_CAP",
    "LANE_DEGRADED", "LANE_CLOSED", "VERIFY_MISCONFIGURED", "LEASE_BUSY", "SPLIT_REQUIRED",
    "GUARD_TERMINAL", "CLAIM_MISMATCH", "CANCELLED", "CHEAT_SUSPECTED", "SPEC_GAP", "STUCK",
    "ORACLE_SUSPECT", "NEEDS_RULING", "TCR_FILED", "WAITING_LANE", "INPUT_REQUIRED",
})
# Vendors whose own meters BY2 reconciles against (coordinator and worker spend).
BY2_VENDORS = ("anthropic", "deepseek")
PASS, FAIL, NM = "PASS", "FAIL", "NOT_MEASURED"


# ---------- statistics (pure Python, no scipy) ----------

def _binom_cdf(k: int, n: int, p: float) -> float:
    if p <= 0:
        return 1.0
    if p >= 1:
        return 1.0 if k >= n else 0.0
    return sum(math.comb(n, i) * p**i * (1 - p) ** (n - i) for i in range(k + 1))


def cp_upper(k: int, n: int, alpha: float = 0.05) -> float:
    """One-sided Clopper-Pearson upper bound: largest p with P(X <= k) >= alpha."""
    if k >= n:
        return 1.0
    lo, hi = k / n, 1.0
    for _ in range(100):
        mid = (lo + hi) / 2
        if _binom_cdf(k, n, mid) > alpha:
            lo = mid
        else:
            hi = mid
    return hi


def cohen_kappa(a: list[str], b: list[str]) -> float:
    n = len(a)
    po = sum(x == y for x, y in zip(a, b, strict=True)) / n
    ca, cb = Counter(a), Counter(b)
    pe = sum(ca[c] * cb[c] for c in set(a) | set(b)) / (n * n)
    return 1.0 if pe >= 1 else (po - pe) / (1 - pe)


def bootstrap_ratio(rows: list[tuple[bool, float]], reps: int = 2000, seed: int = 0
                    ) -> tuple[float, float, int]:
    """Paired bootstrap of total tokens / accepted count; returns (lo, hi, empty replicates)."""
    rng = random.Random(seed)
    n, vals, empty = len(rows), [], 0
    for _ in range(reps):
        pick = [rng.choice(rows) for _ in range(n)]
        acc = sum(a for a, _ in pick)
        if acc == 0:
            empty += 1
            continue
        vals.append(sum(t for _, t in pick) / acc)
    vals.sort()
    return vals[int(0.025 * len(vals))], vals[int(0.975 * len(vals)) - 1], empty


def _finite(x: object, *, positive: bool = False) -> float | None:
    if isinstance(x, bool) or not isinstance(x, (int, float)):
        return None
    v = float(x)
    if not math.isfinite(v) or v < 0 or (positive and v == 0):
        return None
    return v


# ---------- rows ----------

def _jsonl(path: Path) -> list[dict] | None:
    if not path.is_file():
        return None
    return [json.loads(line) for line in path.read_text().splitlines() if line.strip()]


def row_replay() -> tuple[str, str]:
    if not REPLAY_FILE.is_file():
        return NM, f"{REPLAY_FILE.relative_to(ROOT)} does not exist"
    with tempfile.TemporaryDirectory() as td:
        xml = Path(td) / "r.xml"
        proc = subprocess.run(
            ["uv", "run", "pytest", "-q", str(REPLAY_FILE), f"--junitxml={xml}"],
            cwd=ROOT, capture_output=True, text=True, timeout=900,
        )
        if not xml.is_file():
            return FAIL, "pytest wrote no report"
        tree = ET.parse(xml)
    return judge_replay(proc.returncode, tree.getroot())


def judge_replay(returncode: int, root: ET.Element) -> tuple[str, str]:
    """Exactly one clean testcase named test_replay_<CASE> per case; pytest exit 0."""
    suites = [root] if root.tag == "testsuite" else list(root.iter("testsuite"))
    if any(int(su.get("errors", "0")) for su in suites):
        return FAIL, "the replay suite reported collection or setup errors"
    names = [tc.get("name", "") for tc in root.iter("testcase")]
    clean = {tc.get("name", "") for tc in root.iter("testcase") if not list(tc)}
    ok, bad = 0, []
    for case in REPLAYS:
        name = f"test_replay_{case}"
        if names.count(name) == 1 and name in clean:
            ok += 1
        else:
            bad.append(case if name in names else f"{case}(missing)")
    status = PASS if ok == len(REPLAYS) and returncode == 0 else FAIL
    wrong = f"; wrong: {', '.join(bad)}" if bad else ""
    rc = "" if returncode == 0 else f"; pytest exit {returncode}"
    return status, f"{ok}/{len(REPLAYS)} right status{wrong}{rc}"


def _bad_c3_row(r: dict) -> str | None:
    for key in ("end_status", "reader_status"):
        if r.get(key) not in STATUSES:
            return f"{key} {r.get(key)!r} is not a status"
    if r.get("sampled_by") not in ("stratified", "random"):
        return f"sampled_by {r.get('sampled_by')!r}"
    fams = [r.get("reader_family"), r.get("builder_family")]
    if not all(isinstance(f, str) and f.strip() for f in fams):
        return "reader_family and builder_family must both be named"
    if fams[0].strip().lower() == fams[1].strip().lower():
        return "a reader shares the builder's family"
    v = r.get("status_version")
    if isinstance(v, bool) or not isinstance(v, int) or v < 1:
        return f"status_version {v!r}"
    return None


def row_c3() -> tuple[str, str]:
    try:
        rows = _jsonl(S0 / "c3-sample.jsonl")
    except ValueError:
        return FAIL, "c3-sample.jsonl is not valid JSON lines"
    if not rows:
        return NM, "wiki/status/s0/c3-sample.jsonl missing or empty"
    for i, r in enumerate(rows, 1):
        why = _bad_c3_row(r) if isinstance(r, dict) else "row is not an object"
        if why:
            return FAIL, f"row {i}: {why}"
    if len({r["status_version"] for r in rows}) != 1:
        return FAIL, "sample mixes status versions"
    strat = Counter(r["end_status"] for r in rows if r["sampled_by"] == "stratified")
    rand = [r for r in rows if r["sampled_by"] == "random"]
    seen = {r["end_status"] for r in rows}
    short = sorted(s for s in seen if strat[s] < 5)
    if short or len(rand) < 30:
        under = ", ".join(short) or "none"
        return NM, f"sample too small: random {len(rand)}/30; under 5 stratified: {under}"
    # Population bound and kappa from the random sample only (stratified rows oversample).
    engine = [r["end_status"] for r in rand]
    reader = [r["reader_status"] for r in rand]
    k = sum(x != y for x, y in zip(engine, reader, strict=True))
    ub, kap = cp_upper(k, len(rand)), cohen_kappa(engine, reader)
    strat_bad = sum(r["end_status"] != r["reader_status"]
                    for r in rows if r["sampled_by"] == "stratified")
    ok = ub <= 0.10 and kap >= 0.80
    detail = (f"random n={len(rand)} mislabels={k} upper95={ub:.3f} kappa={kap:.2f}; "
              f"stratified mislabels={strat_bad} (each opens a fix task)")
    return (PASS if ok else FAIL), detail


def row_by2() -> tuple[str, str]:
    path = S0 / "by2.json"
    if not path.is_file():
        return NM, "wiki/status/s0/by2.json missing"
    try:
        data = json.loads(path.read_text())
        vendors = data["vendors"]
        assert isinstance(vendors, dict)
    except (ValueError, KeyError, AssertionError):
        return FAIL, "by2.json lacks a vendors object"
    missing = [v for v in BY2_VENDORS if v not in vendors]
    if missing:
        return NM, f"no reading for {', '.join(missing)}"
    gaps = {}
    for name in BY2_VENDORS:
        v = vendors[name] if isinstance(vendors[name], dict) else {}
        meter = _finite(v.get("vendor_meter"), positive=True)
        metered = _finite(v.get("metered"))
        if meter is None or metered is None:
            return NM, f"{name}: readings must be finite numbers, vendor meter above 0"
        gaps[name] = abs(metered - meter) / meter
    ok = all(g <= 0.10 for g in gaps.values())
    detail = " ".join(f"{n}={g:.1%}" for n, g in sorted(gaps.items()))
    return (PASS if ok else FAIL), f"window {data.get('window', '?')}: {detail}"


def row_c1(by2_status: str) -> tuple[str, str]:
    if by2_status != PASS:
        return NM, "BY2 not passing, so C1 cannot be trusted"
    try:
        rows = _jsonl(S0 / "c1-tasks.jsonl")
    except ValueError:
        return FAIL, "c1-tasks.jsonl is not valid JSON lines"
    if not rows:
        return NM, "wiki/status/s0/c1-tasks.jsonl missing or empty"
    pairs: list[tuple[bool, float]] = []
    for i, r in enumerate(rows, 1):
        tok = _finite(r.get("coord_tokens")) if isinstance(r, dict) else None
        acc = r.get("accepted") if isinstance(r, dict) else None
        if tok is None or not isinstance(acc, bool):
            return FAIL, f"row {i}: accepted must be a bool, coord_tokens finite and >= 0"
        pairs.append((acc, tok))
    n_acc = sum(a for a, _ in pairs)
    if n_acc < 10:
        return NM, f"{n_acc}/10 accepted tasks"
    point = sum(t for _, t in pairs) / n_acc  # failed tasks' tokens count too
    lo, hi, empty = bootstrap_ratio(pairs)
    return PASS, (f"{point:,.0f} coordinator tokens per accepted task (95% {lo:,.0f}-{hi:,.0f}), "
                  f"n={len(pairs)}, empty replicates {empty}")


def row_g12() -> tuple[str, str]:
    try:
        r = subprocess.run(["uv", "run", "subagent", "census", "--json"], cwd=ROOT,
                           capture_output=True, text=True, timeout=300)
    except (OSError, subprocess.TimeoutExpired) as exc:
        return NM, f"census failed to run: {exc}"
    if r.returncode != 0:
        return NM, "`subagent census --json` not available"
    return judge_g12(r.stdout)


def judge_g12(stdout: str) -> tuple[str, str]:
    try:
        data = json.loads(stdout)
    except ValueError:
        return FAIL, "census output is not JSON"
    counts = {}
    for k in ("AU1", "RK1", "RV1"):
        v = data.get(k) if isinstance(data, dict) else None
        if isinstance(v, bool) or not isinstance(v, int) or v < 0:
            return FAIL, f"census {k} must be a non-negative integer, got {v!r}"
        counts[k] = v
    ok = all(v == 0 for v in counts.values())
    return (PASS if ok else FAIL), " ".join(f"{k}={v}" for k, v in counts.items())


def main(argv: list[str]) -> int:
    results = {"REPLAY": row_replay(), "C3": row_c3()}
    results["BY2"] = row_by2()
    results["C1"] = row_c1(results["BY2"][0])
    results["G12"] = row_g12()
    if "--json" in argv:
        out = {k: {"status": s, "detail": d} for k, (s, d) in results.items()}
        print(json.dumps(out, indent=2))
    else:
        for k, (s, d) in results.items():
            print(f"{s:<13} {k:<7} {d}")
    ok = all(s == PASS for s, _ in results.values())
    print(f"S0 gate: {'PASS' if ok else 'NOT DONE'}")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
