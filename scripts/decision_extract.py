"""Extract every decision from wiki/decisions.md, marking the owner's own calls.

Usage: python3 -I scripts/decision_extract.py wiki/decisions.md > out.md

Each entry starts at a "## " heading. An entry is the owner's when its heading or any body
line names the owner. The match is broad on purpose: a narrower one missed "the owner's hard requirement".
For every entry the output keeps the heading and, for owner entries, every line that names
the owner, verbatim, so a reviewer can check a requirement list against the record without
trusting a summary.
"""

import re
import sys

OWNER = re.compile(r"\b(the owner|Gary)\b")  # early entries call the owner Gary


def entries(text):
    cur = None
    for line in text.splitlines():
        if line.startswith("## "):
            if cur:
                yield cur
            cur = {"head": line[3:].strip(), "body": []}
        elif cur is not None:
            cur["body"].append(line)
    if cur:
        yield cur


def main(path):
    items = list(entries(open(path, encoding="utf-8").read()))
    owner = [e for e in items if OWNER.search(e["head"]) or any(OWNER.search(l) for l in e["body"])]
    print(f"# Decision extract from {path}\n")
    print(f"Entries: {len(items)}. With the owner's own words or calls: {len(owner)}.\n")
    print("## Owner entries (lines naming the owner, verbatim)\n")
    for e in owner:
        print(f"### {e['head']}\n")
        for l in e["body"]:
            if OWNER.search(l):
                print(l)
        print()
    print("## All entries (headings)\n")
    for e in items:
        mark = " [OWNER]" if e in owner else ""
        print(f"- {e['head']}{mark}")


MACHINE = ("You are a security supervisor", "Another Claude session sent", "This session is being continued")


def owner_messages(folder):
    """Print every message the owner typed in this project's interactive sessions, oldest first.

    Headless runs (entrypoint sdk-cli), subagent turns, meta records, tool results and
    machine-written prompts are left out. Text goes through the project's secret redaction.
    """
    import glob
    import json
    import os

    sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))
    from subagent.secrets import redact_secrets

    rows = []
    for f in glob.glob(os.path.join(folder, "*.jsonl")):
        for line in open(f, encoding="utf-8", errors="ignore"):
            try:
                d = json.loads(line)
            except ValueError:
                continue
            if d.get("type") != "user" or d.get("isSidechain") or d.get("isMeta"):
                continue
            if d.get("entrypoint") not in ("claude-desktop", "cli"):
                continue
            m = d.get("message", {}).get("content")
            if isinstance(m, list):
                m = " ".join(x.get("text", "") for x in m if isinstance(x, dict) and x.get("type") == "text")
            if not isinstance(m, str) or not m.strip() or m.lstrip().startswith("<") or m.startswith(MACHINE):
                continue
            rows.append((d.get("timestamp", ""), os.path.basename(f)[:8], redact_secrets(m.strip())))
    rows.sort()
    print(f"# Owner messages ({len(rows)}), oldest first\n")
    for ts, sess, text in rows:
        print(f"- {ts[:16]} [{sess}] " + text.replace("\n", " ")[:1500])


if __name__ == "__main__":
    if len(sys.argv) > 2 and sys.argv[1] == "--messages":
        owner_messages(sys.argv[2])
    else:
        main(sys.argv[1] if len(sys.argv) > 1 else "wiki/decisions.md")
