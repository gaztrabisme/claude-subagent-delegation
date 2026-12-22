"""Cross-check an unattended campaign against raw records and replay each returned patch."""

from __future__ import annotations

import argparse
import datetime as dt
import json
from collections import Counter
from pathlib import Path

from audit import accepted, read
from qualify import GAP, GUIDANCE, LIMIT, PATTERN, TIMEOUT, wheel_check
from run import IMAGE, ROOT, VERIFY, digest, fixture, replay
from tasks import TASKS


def audit_release(output, wheel, manual):
    plan = read(output / "plan.json")
    assert all(plan[k] == v for k, v in wheel_check(wheel, output / "venv").items())
    assert plan["pattern"] == PATTERN and plan["order"] == sorted(TASKS)
    assert plan["max_attempts"] == LIMIT and plan["timeout"] == TIMEOUT and plan["gap"] == GAP
    ledger = read(output / "result.json")
    assert ledger["protocol"] == plan
    attempts = ledger["attempts"]
    events = [json.loads(line) for line in (output / "attempts.jsonl").read_text().splitlines()]
    starts = [r for r in events if "result" not in r]
    assert [r for r in events if "result" in r] == attempts

    def identity(event):
        return (event["job"], event["number"], event["provider"])

    assert Counter(map(identity, starts)) == Counter(map(identity, attempts))
    sessions = output / "sessions"
    records = [json.loads(line) for line in (sessions / "trace.jsonl").read_text().splitlines()]
    runs = {r["run_id"]: r for r in records if r["kind"] == "run"}
    assert len(runs) == sum(r["kind"] == "run" for r in records)
    available = list(dict.fromkeys(PATTERN))
    checked = {}
    final = {}
    seen = set()
    for i, n in enumerate(plan["order"]):
        group = [e for e in attempts if e["job"] == n]
        assert 1 <= len(group) <= LIMIT
        first = available.index(PATTERN[i % len(PATTERN)])
        prompt, stub, _, public, suite = fixture(n)
        path, fn, *_ = TASKS[n]
        checked[n] = {
            "source": path,
            "function": fn,
            "public_sha256": digest(public),
            "all_sha256": digest(suite),
            "cases": suite.count("    def test_"),
        }
        passed = False
        for number, e in enumerate(group, 1):
            assert not passed and e["number"] == number
            assert e["provider"] == available[(first + number - 1) % len(available)]
            row = e.get("record")
            if not row:
                assert e["result"].startswith("runner_")
                continue
            run_id = row["run_id"]
            assert run_id not in seen
            seen.add(run_id)
            trace = runs[run_id]
            done = read(sessions / "done" / (run_id + ".json"))
            assert trace["lane"] == e["provider"] == row["provider"] == done["provider"]
            assert trace["entry"] == "mcp" and trace["guard"] == "container"
            assert done["fallback"] == "none"
            assert done["state"] == trace["state"] == row["state"]
            assert (
                row["verified"]
                == trace.get("extra", {}).get("verified", False)
                == done.get("verified", False)
            )
            assert trace["usage"] == row["usage"] and trace["cost"]["provider_usd"] == row["usd"]
            assert row["fixture"] == digest(stub) and row["checks"] == digest(suite)
            hint = (
                " Read test_public.py before editing and check exact expected types and shapes."
                if number > 1
                else ""
            )
            assert row["prompt"] == digest(prompt + hint + GUIDANCE)
            folder = output / f"{n}-{number}"
            assert not (folder / "worktree").exists()
            if row["scope"]:
                assert done["applied_files"] == ["module.py"] and not done["refused_files"]
                assert done["verification"]["command"] == VERIFY
                answer = (folder / "returned.py").read_text()
                assert digest(answer) == row["returned"]
                assert replay(answer, suite) == row["independent"]
            passed = accepted(row)
            assert passed == (e["result"] == "accepted")
            e["finished"] = dt.datetime.fromtimestamp(trace["ts"], dt.UTC).isoformat()
        final[n] = passed
        print(n, fn, len(group), passed, flush=True)
    assert len(checked) == 20 and seen == set(runs)
    assert seen == {p.stem for p in (sessions / "done").glob("run-*.json")}
    assert manual.issubset(set(checked))
    for event in attempts:
        if event["manual"]:
            manual.add(event["job"])
    first = [e for e in attempts if e["number"] == 1]
    retries = [e for e in attempts if e["number"] > 1]
    summary = {
        "tasks": len(first),
        "initial": dict(Counter(e["result"] for e in first)),
        "automatic_retry_outcomes": dict(Counter(e["result"] for e in retries)),
        "accepted": sum(final.values()),
        "unresolved": [i for i, ok in final.items() if not ok],
        "attempts": len(attempts),
        "tasks_retried": sorted({e["job"] for e in retries}),
        "manual_tasks_declared": sorted(manual),
        "worker_usd": round(sum(e["record"]["usd"] for e in attempts if "record" in e), 10),
        "worker_seconds": round(
            sum(e["record"]["elapsed_seconds"] for e in attempts if "record" in e), 2
        ),
        "pass": sum(final.values()) >= 19 and len(manual) <= 1,
    }
    assert len(first) == 20
    assert summary["accepted"] == ledger["summary"]["accepted"]
    evidence = {
        "protocol": plan,
        "fixtures": checked,
        "verifier": read(ROOT / "vm_images.lock")[IMAGE],
        "verification": VERIFY,
        "summary": summary,
        "attempts": attempts,
    }
    if any(x in json.dumps(evidence) for x in ("/Users/", "/private/tmp/", "Bearer ", "API_KEY")):
        raise ValueError("Inspect evidence before sharing")
    return evidence


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    parser.add_argument("wheel", type=Path)
    parser.add_argument("evidence", type=Path)
    parser.add_argument(
        "--manual-tasks", required=True, help="Comma-separated job numbers, or none"
    )
    a = parser.parse_args()
    manual = set() if a.manual_tasks == "none" else set(map(int, a.manual_tasks.split(",")))
    result = audit_release(a.output, a.wheel, manual)
    print(result["summary"])
    a.evidence.write_text(json.dumps(result, indent=2) + "\n")
    if not result["summary"]["pass"]:
        raise SystemExit(1)
