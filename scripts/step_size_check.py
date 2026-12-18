"""Step-size gate: refuse a build step that has grown past twice its line budget.

Usage: python3 -I scripts/step_size_check.py --workspace DIR --base REV --budget-lines N

Prints the diff size of the working tree against REV (added + removed lines, excluding
paths under tests/ and report/). Exits 1 with "STOP: over 2x budget, split the step"
when the size is over 2*N, else 0.
"""
import argparse
import subprocess
import sys

EXCLUDE = (":(exclude)tests", ":(exclude)report")


def diff_size(workspace: str, base: str) -> int:
    out = subprocess.run(
        ["git", "-C", workspace, "diff", "--numstat", base, "--", ".", *EXCLUDE],
        capture_output=True, text=True, check=True,
    ).stdout
    total = 0
    for line in out.splitlines():
        added, removed, _ = line.split("\t", 2)
        if added != "-":  # binary files report "-"
            total += int(added) + int(removed)
    return total


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--workspace", required=True)
    ap.add_argument("--base", required=True)
    ap.add_argument("--budget-lines", type=int, required=True)
    args = ap.parse_args(argv)
    size = diff_size(args.workspace, args.base)
    print(f"diff size: {size} lines (budget {args.budget_lines}, limit {2 * args.budget_lines})")
    if size > 2 * args.budget_lines:
        print("STOP: over 2x budget, split the step")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
