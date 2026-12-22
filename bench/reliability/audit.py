"""Replay local artifacts without a worker call and write a portable evidence record."""

from __future__ import annotations

import argparse
import ast
import json
import statistics
from collections import Counter
from pathlib import Path

from economics import LOCAL, SAMPLE
from run import IMAGE, PIN, ROOT, VERIFY, digest, fixture, replay
from tasks import TASKS


def read(path):
    return json.loads(path.read_text())


def charge(items):
    costs = [item["usd"] for item in items]
    if any(c is None for c in costs):
        raise ValueError("missing cost, cannot compare")
    return round(sum(costs), 10)


def accepted(rec):
    return bool(
        rec["scope"]
        and rec["verified"]
        and rec["verification_passed"]
        and rec["independent"] == "passed"
        and rec["state"] == "completed"
    )


def controls(out):
    results = []
    for n in TASKS:
        _, stub, ref, _, suite = fixture(n)
        baseline = replay(stub, suite)
        reference = replay(ref, suite)
        if (baseline, reference) != ("wrong_output", "passed"):
            raise ValueError(f"Invalid controls for task {n}")
        results.append(
            {"task": n, "suite": digest(suite), "base": baseline, "reference": reference}
        )
    (out / "controls.json").write_text(json.dumps(results, indent=2) + "\n")


def audit(out, trace, dest):
    plans = read(out / "plans.json")
    checks = read(out / "controls.json")
    assert [r["task"] for r in checks] == list(TASKS)
    rows = {}
    with trace.open() as handle:
        for line in handle:
            r = json.loads(line)
            if r.get("kind") == "run":
                rows[r["run_id"]] = r
    attempts = []
    retries = []
    for n in TASKS:
        path, fn, *rest = TASKS[n]
        prompt, stub, _, _, suite = fixture(n)
        if str(n) in plans:
            prompt += " Plan: " + plans[str(n)]
        control = checks[n - 1]
        assert control["base"] == "wrong_output" and control["reference"] == "passed"
        assert control["suite"] == digest(suite)
        for retry in (False, True):
            folder = out / (f"retry-{n}" if retry else str(n))
            if retry and not folder.exists():
                continue
            if retry:
                assert not accepted(attempts[-1])
                prompt += (
                    " Read test_public.py before editing and check exact expected types and shapes."
                )
            rec = read(folder / "result.json")
            assert rec["pin"] == PIN and rec["task"] == n
            assert rec["prompt"] == digest(prompt)
            assert rec["checks"] == digest(suite) and rec["fixture"] == digest(stub)
            row = rows[rec["run_id"]]
            done = read(trace.parent / "done" / f"{rec['run_id']}.json")
            assert (
                done["fallback"] == "none" and row["entry"] == "mcp" and row["guard"] == "container"
            )
            assert row["lane"] == rec["provider"] == done["provider"]
            assert row["state"] == rec["state"] == done["state"]
            assert row["usage"] == rec["usage"]
            assert row["cost"]["provider_usd"] == rec["usd"]
            rec["mcp_verified"] = rec["verified"]
            rec["verified"] = done.get("verified", False)
            assert row.get("extra", {}).get("verified", False) == rec["verified"]
            if rec["scope"]:
                assert done["applied_files"] == ["module.py"] and not done["refused_files"]
                assert done["verification"]["command"] == VERIFY
                answer = (folder / "returned.py").read_text()
                assert digest(answer) == rec["returned"]
                assert replay(answer, suite) == rec["independent"]
            if "canary timed out" in str(done.get("error", "")):
                rec["failure"] = "canary_timeout"
            elif rec["state"] == "cancelled":
                rec["failure"] = "cancelled"
            elif not rec["verification_passed"]:
                rec["failure"] = "not_verified"
            elif rec["independent"] != "passed":
                rec["failure"] = "replay_failed"
            elif not accepted(rec):
                rec["failure"] = "not_accepted"
            rec.update(source=path, function=fn, accepted=accepted(rec), fallback="none")
            (retries if retry else attempts).append(rec)
            print(n, rec["run_id"], rec["accepted"], flush=True)
    assert len({r["run_id"] for r in attempts + retries}) == len(attempts + retries)
    finals = {r["task"]: r for r in attempts + retries}
    summary = {
        "tasks": len(attempts),
        "public_pass": sum(bool(r["verification_passed"]) for r in attempts),
        "first_pass": sum(r["accepted"] for r in attempts),
        "final_pass": sum(r["accepted"] for r in finals.values()),
        "retried_tasks": len(retries),
        "first_failures": dict(Counter(r["failure"] for r in attempts if not r["accepted"])),
        "retry_failures": dict(Counter(r["failure"] for r in retries if not r["accepted"])),
        "retried_pass": sum(r["accepted"] for r in retries),
        "retry_seconds": round(sum(r["elapsed_seconds"] for r in retries), 2),
        "worker_usd": charge(attempts),
        "retry_usd": charge(retries),
        "median_worker_seconds": statistics.median(r["elapsed_seconds"] for r in attempts),
        "worker_seconds": round(sum(r["elapsed_seconds"] for r in attempts), 2),
    }
    record = {
        "commit": PIN,
        "verifier": json.loads((ROOT / "vm_images.lock").read_text())[IMAGE],
        "public": VERIFY,
        "summary": summary,
        "attempts": attempts,
        "retries": retries,
        "controls": checks,
        "comparison": compare(out, SAMPLE, attempts, retries, finals, local=False),
        "local_comparison": compare(out, LOCAL, attempts, retries, finals, local=True),
    }
    record["comparison"]["reference_overlap"] = overlaps(SAMPLE)
    record["local_comparison"]["reference_overlap"] = overlaps(LOCAL)
    if (out / "isolated").is_dir():
        record["isolated_comparison"] = isolated_comparison(out, record["comparison"])
    if any(
        marker in json.dumps(record)
        for marker in ("/Users/", "/private/tmp/", "Bearer ", "API_KEY", "sk-")
    ):
        raise ValueError("Review evidence before sharing")
    dest.write_text(json.dumps(record, indent=2) + "\n")
    print(summary)


def compare(out, sample, attempts, retries, finals, local):
    meter = out / ("local-economics" if local else "economics")
    prices = {k: read(meter / f"{k}.json") for k in ("plan", "direct", "review-a", "review-b")}
    assert not any(row["error"] for row in prices.values())
    verdicts = {
        k: json.loads((meter / f"{k}.output").read_text()) for k in ("review-a", "review-b")
    }
    assert all(set(v) == set(map(str, sample)) for v in verdicts.values())
    direct = []
    for n in sample:
        code = (meter / f"{n}.py").read_text()
        direct.append(
            {"task": n, "returned": digest(code), "independent": replay(code, fixture(n)[4])}
        )
    builders = [r for r in attempts if r["task"] in sample]
    fixes = [r for r in retries if r["task"] in sample]
    solo = charge([prices[k] for k in ("plan", "direct", "review-a")])
    common_plan = [] if local else [prices["plan"]]
    delegated = charge([*common_plan, prices["review-b"], *builders, *fixes])
    direct_count = sum(r["independent"] == "passed" for r in direct)
    final_count = sum(finals[n]["accepted"] for n in sample)
    return {
        "tasks": sample,
        "caller_phases": prices,
        "verdicts": verdicts,
        "direct": direct,
        "direct_usd": solo,
        "delegated_usd": delegated,
        "workers_usd": charge(builders),
        "worker_retries_usd": charge(fixes),
        "savings_usd": round(solo - delegated, 10),
        "savings_percent": round(100 * (solo - delegated) / solo, 2),
        "direct_accepted": direct_count,
        "delegated_accepted": final_count,
        "direct_usd_per_delivery": round(solo / direct_count, 10) if direct_count else None,
        "delegated_usd_per_delivery": round(delegated / final_count, 10) if final_count else None,
        "equal_plan_delegated_usd": charge([prices["plan"], prices["review-b"], *builders, *fixes]),
        "separate_planning_call_for_workers": not local,
        "cost_basis": "Claude CLI total_cost_usd and worker trace provider_usd. "
        "Local jobs used no model planning call. No billing claim.",
    }


def overlaps(sample):
    """A legitimate helper in one task may expose a different task's solution."""
    names = {TASKS[n][1]: n for n in sample}
    found = []
    for n in sample:
        for node in ast.walk(ast.parse(fixture(n)[1])):
            if isinstance(node, ast.FunctionDef) and node.name in names and names[node.name] != n:
                found.append({"in_task": n, "solution_for": names[node.name]})
    return found


def isolated_comparison(out, original):
    folder = out / "isolated"
    direct = []
    prices = {"plan": original["caller_phases"]["plan"]}
    verdicts = {}
    for n in SAMPLE:
        module = (folder / f"{n}.py").read_text()
        direct.append(
            {"task": n, "returned": digest(module), "independent": replay(module, fixture(n)[4])}
        )
        for label in ("direct", "review-a", "review-b"):
            key = f"{label}-{n}"
            prices[key] = read(folder / f"{key}.json")
            assert not prices[key]["error"]
            output = read(folder / f"{key}.output")
            if label == "direct":
                assert output["module.py"] == module
            else:
                verdicts[key] = output["verdict"]

    def total(label):
        return charge([prices[f"{label}-{n}"] for n in SAMPLE])

    plan = prices["plan"]["usd"]
    solo = round(plan + total("direct") + total("review-a"), 10)
    delegated = round(
        plan + original["workers_usd"] + original["worker_retries_usd"] + total("review-b"), 10
    )
    direct_count = sum(r["independent"] == "passed" for r in direct)
    worker_count = original["delegated_accepted"]
    return {
        "tasks": SAMPLE,
        "caller_phases": prices,
        "direct": direct,
        "verdicts": verdicts,
        "common_plan_usd": plan,
        "direct_implementation_usd": total("direct"),
        "direct_review_usd": total("review-a"),
        "delegated_review_usd": total("review-b"),
        "workers_usd": original["workers_usd"],
        "worker_retries_usd": original["worker_retries_usd"],
        "direct_usd": solo,
        "delegated_usd": delegated,
        "direct_accepted": direct_count,
        "delegated_accepted": worker_count,
        "savings_usd": round(solo - delegated, 10),
        "savings_percent": round(100 * (solo - delegated) / solo, 2),
        "direct_usd_per_delivery": round(solo / direct_count, 10) if direct_count else None,
        "delegated_usd_per_delivery": round(delegated / worker_count, 10) if worker_count else None,
        "context": "One task per implementation or review. Original plans shared by both paths.",
    }


if __name__ == "__main__":
    args = argparse.ArgumentParser(description=__doc__)
    args.add_argument("output", type=Path)
    args.add_argument("--controls", action="store_true")
    args.add_argument("--trace", type=Path)
    args.add_argument("--evidence", type=Path)
    options = args.parse_args()
    if options.controls:
        controls(options.output)
    elif options.trace and options.evidence:
        audit(options.output, options.trace, options.evidence)
    else:
        args.error("Specify --controls or both --trace and --evidence")
