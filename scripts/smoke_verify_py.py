#!/usr/bin/env python3
"""Live smoke for the verify-py image (IMG-2): python and pytest work offline as uid 1000.

Hand-run only (AGENTS.md rule 6): needs Apple `container` running and the image
`subagent-verify-py:v1` already built by `subagent vm build-images`. Never pulls, never
builds, never uses the network: every container runs with `--network none`.

    uv run python scripts/smoke_verify_py.py [--image subagent-verify-py:v1]

Probes:
  1. `python -m pytest --version` (the plain command from the IMG-2 card).
  2. The same under the verify flags the backend uses: -u 1000:1000, --read-only,
     --cap-drop ALL, --tmpfs /tmp; it must report the pytest version in images/pins.toml.
  3. `python` reports the PYTHON_VERSION in images/pins.toml; `python3` is the same file.
  4. A tiny inline test file passes, and a failing one fails, under `python -m pytest`.

Prints one PASS/FAIL line per probe and a final PASS or FAIL. Exit 0 only when all pass.
"""
from __future__ import annotations

import argparse
import shutil
import subprocess
import sys
import tomllib
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
VERIFY_FLAGS = ["-u", "1000:1000", "--read-only", "--cap-drop", "ALL", "--tmpfs", "/tmp"]
PASSING = "def test_ok():\n    assert 1 + 1 == 2\n"
FAILING = "def test_bad():\n    assert 1 + 1 == 3\n"


def run(image: str, script: str, *, flags: list[str] | None = None) -> tuple[int, str]:
    argv = ["container", "run", "--rm", "--network", "none", *(flags or []), image,
            "sh", "-c", script]
    try:
        proc = subprocess.run(argv, capture_output=True, text=True, timeout=180, check=False)
    except subprocess.TimeoutExpired:
        return 124, "timed out after 180 s"
    return proc.returncode, (proc.stdout + proc.stderr).strip()


def inline_test(body: str) -> str:
    quoted = body.replace("'", "'\"'\"'")
    return ("cd /tmp && printf '%s' '" + quoted + "' > test_smoke.py && "
            "python -m pytest -q -p no:cacheprovider test_smoke.py")


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--image", default="subagent-verify-py:v1")
    opts = ap.parse_args()
    if shutil.which("container") is None:
        print("FAIL: the container CLI is not on PATH")
        return 1
    pins = tomllib.loads((REPO / "images" / "pins.toml").read_text())
    want_pytest = pins.get("pytest", {}).get("version", "<no [pytest] pin>")
    want_python = pins["python"]["version"]
    results: list[tuple[str, bool, str]] = []

    code, out = run(opts.image, "python -m pytest --version")
    results.append(("python -m pytest --version", code == 0 and "pytest" in out, out))

    code, out = run(opts.image, "python -m pytest --version", flags=VERIFY_FLAGS)
    results.append((f"pytest {want_pytest} as uid 1000, read-only root",
                    code == 0 and f"pytest {want_pytest}" in out, out))

    where = ("import os, sys; print(os.path.realpath(sys.executable), sys.prefix, "
             "sys.base_prefix, sep=chr(124))")
    code, out = run(opts.image,
                    "id -u && python -c 'import sys; print(sys.version.split()[0])' && "
                    "python3 -c 'import sys; print(sys.version.split()[0])' && "
                    f"python -c '{where}' && python3 -c '{where}'",
                    flags=VERIFY_FLAGS)
    lines = out.splitlines()
    py = lines[3].split("|") if len(lines) >= 5 else []
    py3 = lines[4].split("|") if len(lines) >= 5 else []
    ok = (code == 0 and len(lines) >= 5 and lines[0] == "1000"
          and lines[1] == want_python and lines[2] == want_python
          and len(py) == 3 and len(py3) == 3
          and py[0] == py3[0]
          and py[1] == "/opt/verify" and py3[1] == "/opt/verify"
          and py[2] != py[1] and py3[2] != py3[1])
    results.append((f"python and python3 are Python {want_python} in /opt/verify", ok, out))

    code, out = run(opts.image, inline_test(PASSING), flags=VERIFY_FLAGS)
    results.append(("inline passing test passes", code == 0 and "1 passed" in out, out))

    code, out = run(opts.image, inline_test(FAILING), flags=VERIFY_FLAGS)
    results.append(("inline failing test fails", code == 1 and "1 failed" in out, out))

    for name, passed, detail in results:
        print(f"{'PASS' if passed else 'FAIL'}  {name}")
        if not passed:
            for line in detail.splitlines()[-15:]:
                print(f"      {line}")
    verdict = all(p for _, p, _ in results)
    print("PASS" if verdict else "FAIL")
    return 0 if verdict else 1


if __name__ == "__main__":
    sys.exit(main())
