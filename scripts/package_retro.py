#!/usr/bin/env python3
"""Package retro: the numbers for a package review, computed so nobody types them.

Usage: package_retro.py <PACKAGE> [--json]   (PACKAGE: G10, SV-84, G14 ...)
       package_retro.py --tripwire <PKG>      (quagmire check; exit 1 tripped, 2 no ledger)

Reads wiki/decisions.md entries (lines starting '- HH:MM:') and the gpubox/worker
run records in ~/.subagent-mcp/sessions/done/*.json. Claude subagent tokens go
through scripts/coord_meter.py and only when --projects-dir and --session say
which transcripts to meter; otherwise they are reported "not attributable".
Standard library only.
"""

from __future__ import annotations

import argparse
import datetime as dt
import importlib.util
import json
import re
import sys
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
REPO_ROOT = HERE.parent
DEFAULT_DECISIONS = REPO_ROOT / "wiki" / "decisions.md"
DEFAULT_SESSIONS = Path.home() / ".subagent-mcp" / "sessions" / "done"
DEFAULT_TRACE = DEFAULT_SESSIONS.parent / "trace.jsonl"

ENTRY_RE = re.compile(r"^- (?:(\d{4}-\d{2}-\d{2}) )?(\d{2}):(\d{2}):")
HEADING_RE = re.compile(r"^#{1,6}\s.*?(\d{4}-\d{2}-\d{2})")
DATE_LINE_RE = re.compile(r"^(\d{4}-\d{2}-\d{2})\b")
PKG_RE = re.compile(r"(?<![A-Za-z0-9])(G\d+|SV-?\d+)(?!\d)")
ROLLOVER_GAP_MIN = 6 * 60  # a time that drops by more than this starts a new day
HEADING_NEAR_LINES = 60  # an entry this close under a dated heading is "directly dated"
EXCLUDE_ACCEPT = re.compile(r"(DESIGN|Designs?|Readings?|[Tt]ests?|[Ll]ocked)\W{0,3}$")


def norm_tag(tag: str) -> str:
    """G10 -> G10, sv-84 -> SV84."""
    return tag.replace("-", "").upper()


def _load_coord_meter() -> Any:
    spec = importlib.util.spec_from_file_location("coord_meter", HERE / "coord_meter.py")
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod


def parse_entries(text: str) -> list[dict[str, Any]]:
    """Return every '- HH:MM:' entry with an inferred date and its certainty."""
    entries: list[dict[str, Any]] = []
    date: dt.date | None = None
    heading_line = -10**9
    day_offset = 0
    prev_min: int | None = None
    for no, line in enumerate(text.splitlines(), 1):
        m = HEADING_RE.match(line)
        d = DATE_LINE_RE.match(line)
        if m or d:
            try:
                date = dt.date.fromisoformat((m or d).group(1))  # type: ignore[union-attr]
            except ValueError:
                continue
            heading_line = no
            day_offset = 0
            prev_min = None
            continue
        e = ENTRY_RE.match(line)
        if not e:
            continue
        minute = int(e.group(2)) * 60 + int(e.group(3))
        if e.group(1):  # full date written on the entry: no inference needed
            when = dt.datetime.combine(dt.date.fromisoformat(e.group(1)), dt.time()) + dt.timedelta(
                minutes=minute
            )
            entries.append({"line": no, "time": f"{e.group(2)}:{e.group(3)}", "when": when,
                            "certain": True, "text": line})
            continue
        if prev_min is not None and prev_min - minute > ROLLOVER_GAP_MIN:
            day_offset += 1
        prev_min = minute
        when = None
        if date is not None:
            day = date + dt.timedelta(days=day_offset)
            when = dt.datetime.combine(day, dt.time()) + dt.timedelta(minutes=minute)
        certain = date is not None and day_offset == 0 and no - heading_line <= HEADING_NEAR_LINES
        entries.append(
            {"line": no, "time": f"{e.group(2)}:{e.group(3)}", "when": when,
             "certain": certain, "text": line}
        )
    return entries


def _mentions(text: str) -> list[tuple[int, str]]:
    return [(m.start(), norm_tag(m.group(1))) for m in PKG_RE.finditer(text)]


def _owner(pos: int, mentions: list[tuple[int, str]]) -> str | None:
    """The package a word at `pos` belongs to: nearest earlier mention, else first later one."""
    before = [t for p, t in mentions if p <= pos]
    if before:
        return before[-1]
    return mentions[0][1] if mentions else None


def _round_regex(tag: str) -> re.Pattern[str]:
    base = "SV-?" + tag[2:] if tag.startswith("SV") else tag
    return re.compile(r"(?<![A-Za-z0-9])" + base + r"(?!\d)[-\s]?(A\d+)\b")


def analyse_decisions(entries: list[dict[str, Any]], tag: str) -> dict[str, Any]:
    """Rounds, rejects, tests-locked/signed-off times and escaped defects for `tag`."""
    round_re = _round_regex(tag)
    rounds: list[str] = []
    rejects: list[dict[str, Any]] = []
    accepted_seen = False
    escaped: list[dict[str, Any]] = []
    locked: dict[str, Any] | None = None
    signed: dict[str, Any] | None = None
    mine = 0
    for e in entries:
        text = e["text"]
        ments = _mentions(text)
        if not any(t == tag for _, t in ments):
            continue
        mine += 1
        for m in round_re.finditer(text):
            if m.group(1) not in rounds:
                rounds.append(m.group(1))
        if locked is None and re.search(r"tests locked", text, re.I):
            for m in re.finditer(r"tests locked", text, re.I):
                if _owner(m.start(), ments) == tag:
                    locked = e
                    break
        if signed is None:
            for m in re.finditer(r"SIGNED OFF", text):
                if _owner(m.start(), ments) == tag:
                    signed = e
                    break
        for m in re.finditer(r"\bREJECT\b", text):
            if _owner(m.start(), ments) == tag:
                high = _high_near(text, m.start(), ments, tag)
                rej = {"line": e["line"], "time": e["time"], "high": high}
                rejects.append(rej)
                if accepted_seen:
                    escaped.append({**rej, "after_accepted": True})
                break  # one REJECT verdict per entry
        for m in re.finditer(r"\baccepted\b", text, re.I):
            lead = text[max(0, m.start() - 14):m.start()]
            if _owner(m.start(), ments) == tag and not EXCLUDE_ACCEPT.search(lead):
                accepted_seen = True
                break
    rounds.sort(key=lambda r: int(r[1:]))
    return {
        "round_names": rounds,
        "rounds": len(rounds),
        "entries": mine,
        "reject_entries": rejects,
        "rejects": len(rejects),
        "locked": locked,
        "signed": signed,
        "escaped": escaped,
    }


def _high_near(text: str, pos: int, ments: list[tuple[int, str]], tag: str) -> int:
    """Count 'HIGH' words after a REJECT that belong to `tag` (up to the next package mention)."""
    later = [p for p, t in ments if p > pos and t != tag]
    end = later[0] if later else len(text)
    return len(re.findall(r"\bHIGH\b", text[pos:end]))


def hours_between(
    a: dict[str, Any] | None, b: dict[str, Any] | None, now: dt.datetime
) -> dict[str, Any]:
    if a is None or a["when"] is None:
        return {"hours": None, "note": "no 'tests locked' entry with a date"}
    end = b["when"] if b is not None and b["when"] is not None else now
    certain = a["certain"] and (b is None or b["certain"])
    out: dict[str, Any] = {
        "from": a["when"].isoformat(timespec="minutes"),
        "to": end.isoformat(timespec="minutes"),
        "open": b is None,
        "hours": round((end - a["when"]).total_seconds() / 3600, 2),
        "ambiguous": not certain,
    }
    if b is None:
        out["note"] = "not signed off: measured to now"
    if not certain:
        msg = "dates inferred from the last dated heading and time rollovers, not on the entries"
        out["note"] = (out["note"] + "; " if "note" in out else "") + msg
    return out


def trace_workspaces(trace: Path) -> dict[str, str]:
    """run_id -> workspace from the 'run' records of trace.jsonl (one streamed pass)."""
    out: dict[str, str] = {}
    if not trace.is_file():
        return out
    with trace.open(encoding="utf-8", errors="replace") as fh:
        for line in fh:
            if '"kind": "run"' not in line:
                continue
            try:
                rec = json.loads(line)
            except ValueError:
                continue
            if rec.get("kind") == "run" and rec.get("run_id") and rec.get("workspace"):
                out[str(rec["run_id"])] = str(rec["workspace"])
    return out


def sessions_for(tag: str, sessions_dir: Path, trace: Path | None = None) -> dict[str, Any]:
    """Group worker runs by lane; a run belongs to the package whose workspace the trace names
    (falling back to the workspace path in the run record's text when the trace lacks the run)."""
    wsmap = trace_workspaces(trace) if trace is not None else {}
    slug = tag.lower()
    ws = re.compile(r"(?:k4-|subagent-mcp-wt/|adlc-kit-wt/)" + re.escape(slug) + r"(?![A-Za-z0-9])")
    lanes: dict[str, dict[str, Any]] = {}
    for f in sorted(sessions_dir.glob("*.json")) if sessions_dir.is_dir() else []:
        try:
            raw = f.read_text(encoding="utf-8")
            rec = json.loads(raw)
        except (OSError, ValueError):
            continue
        if not isinstance(rec, dict):
            continue
        run_id = str(rec.get("run_id", f.stem))
        hay = wsmap.get(run_id, raw)
        if not ws.search(hay):
            continue
        usage = rec.get("usage") or {}
        lane = str(rec.get("lane") or rec.get("provider") or "unknown")
        row = lanes.setdefault(lane, {"runs": [], "tokens": 0, "steps": 0, "seconds": 0.0})
        tokens = int(usage.get("total") or 0)
        steps = int(usage.get("steps") or 0)
        secs = float(rec.get("elapsed_seconds") or 0)
        row["runs"].append({"run_id": rec.get("run_id", f.stem), "tokens": tokens, "steps": steps,
                            "seconds": secs, "state": rec.get("state")})
        row["tokens"] += tokens
        row["steps"] += steps
        row["seconds"] = round(row["seconds"] + secs, 1)
    return lanes


def claude_tokens(args: argparse.Namespace, window: tuple[dt.datetime, dt.datetime] | None) -> Any:
    if not args.projects_dir or not args.session:
        return "not attributable (give --projects-dir and --session to meter transcripts)"
    if window is None:
        return "not attributable (no dated window)"
    cm = _load_coord_meter()
    start, end = (w.replace(tzinfo=dt.UTC) for w in window)
    try:
        rep = cm.meter(args.projects_dir, args.session, start, end, {}, None)
    except Exception as exc:  # noqa: BLE001 - report, do not guess
        return f"not attributable ({type(exc).__name__}: {exc})"
    return rep.get("totals", rep)


def build(tag_arg: str, decisions: Path, sessions_dir: Path, now: dt.datetime,
          args: argparse.Namespace | None = None, trace: Path | None = None) -> dict[str, Any]:
    tag = norm_tag(tag_arg)
    entries = parse_entries(decisions.read_text(encoding="utf-8"))
    a = analyse_decisions(entries, tag)
    hrs = hours_between(a["locked"], a["signed"], now)
    lanes = sessions_for(tag, sessions_dir, trace)
    window = None
    if a["locked"] and a["locked"]["when"]:
        end = a["signed"]["when"] if a["signed"] and a["signed"]["when"] else now
        window = (a["locked"]["when"], end)
    ns = args or argparse.Namespace(projects_dir=None, session=None)
    return {
        "package": tag,
        "rounds": {"count": a["rounds"], "names": a["round_names"], "reject_verdicts": a["rejects"],
                   "reject_lines": [r["line"] for r in a["reject_entries"]]},
        "hours": hrs,
        "tokens": {
            "workers_by_lane": {k: dict(v) for k, v in lanes.items()},
            "workers_total": sum(v["tokens"] for v in lanes.values()),
            "claude_subagents": claude_tokens(ns, window),
        },
        "escaped_defects": {
            "high_mentions": sum(e["high"] for e in a["escaped"]),
            "entries": [{"line": e["line"], "time": e["time"], "high": e["high"]}
                        for e in a["escaped"] if e["high"]],
            "reject_after_accepted": len(a["escaped"]),
            "rule": "'HIGH' words in REJECT entries after an 'accepted' entry for the package "
                    "(a count of mentions, not of distinct findings)",
        },
    }


def render(r: dict[str, Any]) -> str:
    rd, h, t, e = r["rounds"], r["hours"], r["tokens"], r["escaped_defects"]
    rows = [
        ("package", r["package"]),
        ("rounds", f"{rd['count']}  ({', '.join(rd['names']) or 'none found'})"),
        ("REJECT verdicts", f"{rd['reject_verdicts']}  (decisions.md lines {rd['reject_lines']})"),
    ]
    if h.get("hours") is None:
        rows.append(("hours", h.get("note", "n/a")))
    else:
        flag = "AMBIGUOUS dates" if h["ambiguous"] else "dated"
        end = "now (open)" if h["open"] else "SIGNED OFF"
        rows.append(("hours", f"{h['hours']}  ({h['from']} -> {h['to']} {end}; {flag})"))
        if h.get("note"):
            rows.append(("", h["note"]))
    for lane, v in t["workers_by_lane"].items():
        rows.append((f"tokens {lane}", f"{v['tokens']:,} over {len(v['runs'])} runs, "
                                       f"{v['steps']} steps, {v['seconds']} s"))
    if not t["workers_by_lane"]:
        rows.append(("tokens workers", "no run records name this package's workspace"))
    cl = t["claude_subagents"]
    rows.append(("tokens claude", cl if isinstance(cl, str) else json.dumps(cl)))
    lines = [x["line"] for x in e["entries"]]
    rows.append(("escaped defects", f"{e['high_mentions']} HIGH mentions in {len(lines)} of "
                                    f"{e['reject_after_accepted']} REJECT entries after an "
                                    f"accepted (lines {lines})"))
    w = max(len(k) for k, _ in rows)
    return "\n".join(f"{k:<{w}}  {v}" for k, v in rows)


FINDINGS_CLASSES = ("input-shape", "path-identity", "who-can-act", "rule-order",
                    "process-lifetime", "other")
DEFAULT_FINDINGS = REPO_ROOT / "wiki" / "status" / "findings"
LEDGER_NAME_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*")


class LedgerError(Exception):
    pass


def read_ledger(path: Path) -> list[dict[str, Any]]:
    """Parse and validate a findings ledger; raise LedgerError naming the bad line."""
    recs: list[dict[str, Any]] = []
    for no, line in enumerate(path.read_text(encoding="utf-8", errors="replace").splitlines(), 1):
        if not line.strip():
            continue
        try:
            rec = json.loads(line)
        except ValueError as e:
            raise LedgerError(f"line {no}: not JSON ({e})") from None
        if not isinstance(rec, dict):
            raise LedgerError(f"line {no}: not a JSON object")
        rnd = rec.get("round")
        if not isinstance(rnd, int) or isinstance(rnd, bool):
            raise LedgerError(f"line {no}: round must be an integer")
        if "fixed_class" in rec:
            if rec["fixed_class"] not in FINDINGS_CLASSES:
                raise LedgerError(f"line {no}: fixed_class must be one of {FINDINGS_CLASSES}")
        else:
            if not isinstance(rec.get("finding"), str) or not rec["finding"].strip():
                raise LedgerError(f"line {no}: finding must be a non-empty string")
            if rec.get("class") not in FINDINGS_CLASSES:
                raise LedgerError(f"line {no}: class must be one of {FINDINGS_CLASSES}")
            if not isinstance(rec.get("source"), str):
                raise LedgerError(f"line {no}: source must be a string")
        recs.append(rec)
    return recs


def tripwire_reasons(recs: list[dict[str, Any]]) -> list[str]:
    """The quagmire tripwire: rule (a) and rule (b) of systems-thinking step 4."""
    reasons: list[str] = []
    finds = [r for r in recs if "finding" in r]
    rounds = sorted({r["round"] for r in finds})
    seen: set[str] = set()
    new_in: dict[int, list[str]] = {}
    for rnd in rounds:
        mine = [r["finding"] for r in finds if r["round"] == rnd]
        keys = {" ".join(t.casefold().split()) for t in mine}
        new_in[rnd] = sorted(keys - seen)
        seen |= keys
    if len(rounds) >= 2 and rounds[-1] == rounds[-2] + 1 and new_in[rounds[-1]] \
            and new_in[rounds[-2]]:
        reasons.append(f"(a) rounds {rounds[-2]} and {rounds[-1]} each found something new "
                       f"({new_in[rounds[-2]][0]!r}; {new_in[rounds[-1]][0]!r})")
    fixed: dict[str, int] = {}
    for r in recs:
        if "fixed_class" in r:
            c = r["fixed_class"]
            fixed[c] = min(fixed.get(c, r["round"]), r["round"])
    for r in sorted(finds, key=lambda x: x["round"]):
        c = r["class"]
        if c in fixed and r["round"] > fixed[c]:
            reasons.append(f"(b) class {c} recurs in round {r['round']} after a fix "
                           f"recorded in round {fixed[c]}")
            break
    return reasons


def tripwire(pkg: str, findings_dir: Path) -> int:
    if not LEDGER_NAME_RE.fullmatch(pkg) or ".." in pkg:
        print(f"tripwire: invalid package name {pkg!r}", file=sys.stderr)
        return 2
    path = findings_dir / f"{pkg}.jsonl"
    if not path.is_file():
        print(f"tripwire: no ledger at {path}", file=sys.stderr)
        return 2
    try:
        recs = read_ledger(path)
    except LedgerError as e:
        print(f"tripwire: malformed ledger {path}: {e}", file=sys.stderr)
        return 2
    reasons = tripwire_reasons(recs)
    if reasons:
        print(f"tripwire: tripped ({pkg}): " + "; ".join(reasons))
        return 1
    print(f"tripwire: clear ({pkg})")
    return 0


def main(argv: list[str] | None = None) -> int:
    summary = (__doc__ or "package retro").splitlines()[0]
    p = argparse.ArgumentParser(prog="package_retro", description=summary)
    p.add_argument("package", nargs="?")
    p.add_argument("--tripwire", metavar="PKG",
                   help="quagmire check on wiki/status/findings/<PKG>.jsonl; exit 1 tripped, "
                        "2 no or bad ledger")
    p.add_argument("--findings-dir", type=Path, default=DEFAULT_FINDINGS)
    p.add_argument("--json", action="store_true")
    p.add_argument("--decisions", type=Path, default=DEFAULT_DECISIONS)
    p.add_argument("--sessions-dir", type=Path, default=DEFAULT_SESSIONS)
    p.add_argument("--trace", type=Path, default=DEFAULT_TRACE)
    p.add_argument("--projects-dir", type=Path)
    p.add_argument("--session", action="append")
    args = p.parse_args(argv)
    if args.tripwire:
        return tripwire(args.tripwire, args.findings_dir)
    if not args.package:
        p.error("PACKAGE or --tripwire PKG is required")
    if not PKG_RE.fullmatch(args.package):
        p.error(f"PACKAGE must look like G10 or SV-84, got {args.package!r}")
    if not args.decisions.is_file():
        print(f"package_retro: missing {args.decisions}", file=sys.stderr)
        return 2
    now = dt.datetime.now()
    rep = build(args.package, args.decisions, args.sessions_dir, now, args, args.trace)
    print(json.dumps(rep, indent=2) if args.json else render(rep))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
