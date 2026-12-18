#!/usr/bin/env python3
"""List questions the coordinator session put to the owner in a time window.

Reads Claude Code session transcripts (JSONL) in a streaming way and reports
assistant tool_use blocks that ask the owner something:
  - ``mcp__ccd_turn__wrap_up`` with a non-empty ``ask`` in its input
  - ``AskUserQuestion`` (one row per question)

Output fields only: timestamp, session id, tool, question text (<= 200 chars).
"""
from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Iterator
from pathlib import Path

DEFAULT_DIR = "~/.claude/projects/-Users-owner-Documents-Work-tools-mcp-subagent-mcp"
WRAP_UP = "mcp__ccd_turn__wrap_up"
ASK = "AskUserQuestion"
MAX_LEN = 200


def _trim(text: str) -> str:
    text = " ".join(text.split())
    return text if len(text) <= MAX_LEN else text[: MAX_LEN - 3] + "..."


def _questions(block: dict) -> Iterator[tuple[str, str]]:
    inp = block.get("input")
    if not isinstance(inp, dict):
        return
    name = block.get("name")
    if name == WRAP_UP:
        ask = inp.get("ask")
        if isinstance(ask, str) and ask.strip():
            yield name, _trim(ask)
    elif name == ASK:
        qs = inp.get("questions")
        if isinstance(qs, list):
            for q in qs:
                text = q.get("question") if isinstance(q, dict) else None
                if isinstance(text, str) and text.strip():
                    yield name, _trim(text)


def scan_file(path: Path, since: str) -> Iterator[dict]:
    """Yield question rows from one transcript, streaming line by line."""
    fallback = path.stem
    with path.open(encoding="utf-8", errors="replace") as fh:
        for line in fh:
            if WRAP_UP not in line and ASK not in line:
                continue
            try:
                rec = json.loads(line)
            except ValueError:
                continue
            if not isinstance(rec, dict) or rec.get("type") != "assistant":
                continue
            msg = rec.get("message")
            content = msg.get("content") if isinstance(msg, dict) else None
            if not isinstance(content, list):
                continue
            ts = rec.get("timestamp")
            ts = ts if isinstance(ts, str) else ""
            if since and ts[:10] < since:
                continue
            sid = rec.get("sessionId")
            sid = sid if isinstance(sid, str) else fallback
            for block in content:
                if isinstance(block, dict) and block.get("type") == "tool_use":
                    for tool, text in _questions(block):
                        yield {"timestamp": ts, "session": sid, "tool": tool,
                               "question": text}


def collect(projects_dir: Path, since: str, session: str | None) -> list[dict]:
    rows: list[dict] = []
    for path in sorted(projects_dir.glob("*.jsonl")):
        for row in scan_file(path, since):
            if session and row["session"] != session:
                continue
            rows.append(row)
    rows.sort(key=lambda r: r["timestamp"])
    return rows


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--projects-dir", default=DEFAULT_DIR)
    ap.add_argument("--since", default="", help="YYYY-MM-DD (inclusive)")
    ap.add_argument("--session", default=None, help="only this session id")
    ap.add_argument("--json", action="store_true", help="JSON output")
    args = ap.parse_args(argv)
    rows = collect(Path(args.projects_dir).expanduser(), args.since, args.session)
    if args.json:
        print(json.dumps({"questions": rows, "total": len(rows)}, indent=2))
    else:
        for r in rows:
            print(f"{r['timestamp']}\t{r['session']}\t{r['tool']}\t{r['question']}")
        print(f"total: {len(rows)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
