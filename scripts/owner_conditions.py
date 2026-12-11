#!/usr/bin/env python3
"""Owner-conditions gate.

The owner's conditions ("do X only after Y", "stop Z") live in a register
(``wiki/status/owner-conditions.json`` by default) and are checked by code
before any loop or dispatch -- never remembered by the coordinator.

Spec: ``.subagent/SPEC-owner-conditions.md``. Stdlib only, Python 3.11.

Commands:
  check  [--register P] [--json] [--cwd D]
  allows KIND [--register P] [--cwd D]
  lift   ID --owner-words "<quote>" [--date D] [--register P]

Library:
  load(path) -> list[dict]            raises ConditionsError on any malformed register
  evaluate(conditions, cwd) -> list[dict]

Fail-closed: an unreadable, malformed, or empty register is always an error
(exit 2 / ConditionsError), never silently treated as "no conditions".
"""
from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import tempfile
from datetime import date
from pathlib import Path
from typing import Any

CHECK_TIMEOUT_SECONDS = 60
SCHEMA_VERSION = 1

_ID_RE = re.compile(r"^[A-Z0-9-]+$")

TOP_LEVEL_FIELDS = ("schema", "conditions")
CONDITION_FIELDS = ("id", "owner_words", "recorded", "blocks", "checks", "lifted_by")
LIFTED_FIELDS = ("owner_words", "date")

_REPO_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_REGISTER = _REPO_ROOT / "wiki" / "status" / "owner-conditions.json"


class ConditionsError(Exception):
    """The register is unreadable or malformed. Callers must fail closed."""


def _try_date(value: Any):
    """Return datetime.date for an ISO YYYY-MM-DD string, else None."""
    if not isinstance(value, str):
        return None
    try:
        return date.fromisoformat(value)
    except ValueError:
        return None


def _validate_condition(raw: Any, index: int) -> None:
    where = f"conditions[{index}]"
    if not isinstance(raw, dict):
        raise ConditionsError(f"{where}: expected an object, got {type(raw).__name__}")
    missing = [f for f in CONDITION_FIELDS if f not in raw]
    if missing:
        raise ConditionsError(f"{where}: missing field(s) {', '.join(missing)}")
    unknown = sorted(f for f in raw if f not in CONDITION_FIELDS)
    if unknown:
        raise ConditionsError(f"{where}: unknown field(s) {', '.join(unknown)}")

    cid = raw["id"]
    if not isinstance(cid, str) or not _ID_RE.match(cid):
        raise ConditionsError(
            f"{where}: field 'id' must match [A-Z0-9-]+, got {cid!r}")

    words = raw["owner_words"]
    if not isinstance(words, str) or not words.strip():
        raise ConditionsError(
            f"{where} ({cid}): field 'owner_words' must be a non-empty string")

    if _try_date(raw["recorded"]) is None:
        raise ConditionsError(
            f"{where} ({cid}): field 'recorded' must be an ISO date (YYYY-MM-DD), "
            f"got {raw['recorded']!r}")

    for field in ("blocks", "checks"):
        value = raw[field]
        if not isinstance(value, list) or not value:
            raise ConditionsError(
                f"{where} ({cid}): field '{field}' must be a non-empty list, "
                f"got {value!r}")
        if not all(isinstance(v, str) and v.strip() for v in value):
            raise ConditionsError(
                f"{where} ({cid}): field '{field}' must contain non-empty strings")

    lifted = raw["lifted_by"]
    if lifted is not None:
        if not isinstance(lifted, dict):
            raise ConditionsError(
                f"{where} ({cid}): field 'lifted_by' must be null or an object, "
                f"got {lifted!r}")
        lmissing = [f for f in LIFTED_FIELDS if f not in lifted]
        if lmissing:
            raise ConditionsError(
                f"{where} ({cid}): 'lifted_by' missing field(s) {', '.join(lmissing)}")
        lunknown = sorted(f for f in lifted if f not in LIFTED_FIELDS)
        if lunknown:
            raise ConditionsError(
                f"{where} ({cid}): 'lifted_by' unknown field(s) {', '.join(lunknown)}")
        lwords = lifted["owner_words"]
        if not isinstance(lwords, str) or not lwords.strip():
            raise ConditionsError(
                f"{where} ({cid}): 'lifted_by.owner_words' must be a non-empty string")
        if _try_date(lifted["date"]) is None:
            raise ConditionsError(
                f"{where} ({cid}): 'lifted_by.date' must be an ISO date (YYYY-MM-DD), "
                f"got {lifted['date']!r}")


def _load_document(path) -> dict:
    """Read and fully validate the register; return the whole document."""
    p = Path(path)
    try:
        raw = p.read_text(encoding="utf-8")
    except OSError as exc:
        raise ConditionsError(f"cannot read register {p}: {exc}") from exc
    try:
        doc = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise ConditionsError(f"register {p} is not valid JSON: {exc}") from exc
    if not isinstance(doc, dict):
        raise ConditionsError(f"register {p}: top level must be an object")
    missing = [f for f in TOP_LEVEL_FIELDS if f not in doc]
    if missing:
        raise ConditionsError(
            f"register {p}: missing top-level field(s) {', '.join(missing)}")
    unknown = sorted(f for f in doc if f not in TOP_LEVEL_FIELDS)
    if unknown:
        raise ConditionsError(
            f"register {p}: unknown top-level field(s) {', '.join(unknown)}")
    schema = doc["schema"]
    if isinstance(schema, bool) or schema != SCHEMA_VERSION:
        raise ConditionsError(
            f"register {p}: unsupported schema {schema!r} (expected {SCHEMA_VERSION})")
    conditions = doc["conditions"]
    if not isinstance(conditions, list) or not conditions:
        raise ConditionsError(
            f"register {p}: 'conditions' must be a non-empty list; an empty register "
            f"is an error, never 'no conditions'")
    seen: set[str] = set()
    for i, cond in enumerate(conditions):
        _validate_condition(cond, i)
        cid = cond["id"]
        if cid in seen:
            raise ConditionsError(f"register {p}: duplicate condition id {cid!r}")
        seen.add(cid)
    return doc


def load(path) -> list[dict]:
    """Load the register at *path*; return its validated condition list.

    Raises ConditionsError on any problem -- never returns [] for a bad register.
    """
    return _load_document(path)["conditions"]


def _run_check(command: str, cwd) -> bool:
    """Run one shell check; True only if it exits 0 within the timeout."""
    try:
        proc = subprocess.run(
            ["/bin/sh", "-c", command],
            cwd=os.fspath(cwd),
            capture_output=True,
            timeout=CHECK_TIMEOUT_SECONDS,
        )
    except (subprocess.TimeoutExpired, OSError):
        return False
    return proc.returncode == 0


def evaluate(conditions: list[dict], cwd) -> list[dict]:
    """Evaluate every condition against *cwd*; one result dict per condition.

    Result keys: id, state (OPEN|MET|LIFTED), blocks, failed_checks, owner_words.
    A condition is LIFTED when lifted_by carries a non-empty owner_words and a
    date (checks are then not run); otherwise MET only if every check exits 0.
    """
    results: list[dict] = []
    for cond in conditions:
        lifted = cond.get("lifted_by")
        if (isinstance(lifted, dict)
                and isinstance(lifted.get("owner_words"), str)
                and lifted["owner_words"].strip()
                and _try_date(lifted.get("date")) is not None):
            results.append({
                "id": cond["id"],
                "state": "LIFTED",
                "blocks": list(cond["blocks"]),
                "failed_checks": [],
                "owner_words": cond["owner_words"],
            })
            continue
        failed = [cmd for cmd in cond["checks"] if not _run_check(cmd, cwd)]
        results.append({
            "id": cond["id"],
            "state": "OPEN" if failed else "MET",
            "blocks": list(cond["blocks"]),
            "failed_checks": failed,
            "owner_words": cond["owner_words"],
        })
    return results


def _repo_root_for(register_path) -> Path:
    """Repo root of the register's directory; the register's dir if none found."""
    start = Path(register_path).resolve().parent
    for d in (start, *start.parents):
        if (d / ".git").exists():
            return d
    return start


def _resolve_cwd(args) -> Path:
    if getattr(args, "cwd", None):
        return Path(args.cwd)
    return _repo_root_for(args.register)


def _write_document_atomic(path: Path, doc: dict) -> None:
    """Write *doc* to *path* atomically: temp file in the same dir + os.replace."""
    data = json.dumps(doc, indent=2, ensure_ascii=False) + "\n"
    fd, tmp_name = tempfile.mkstemp(
        dir=str(path.parent), prefix=f".{path.name}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(data)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp_name, path)
    except BaseException:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def _emit_error(message: str) -> None:
    print(f"owner-conditions: {message}", file=sys.stderr)


def _cmd_check(args) -> int:
    try:
        conditions = load(args.register)
    except ConditionsError as exc:
        _emit_error(str(exc))
        return 2
    results = evaluate(conditions, _resolve_cwd(args))
    if args.json:
        print(json.dumps({"conditions": results}, indent=2))
    else:
        for r in results:
            print(f"{r['id']} {r['state']}  blocks={','.join(r['blocks'])}")
    return 1 if any(r["state"] == "OPEN" for r in results) else 0


def _cmd_allows(args) -> int:
    try:
        conditions = load(args.register)
    except ConditionsError as exc:
        _emit_error(str(exc))
        return 2
    results = evaluate(conditions, _resolve_cwd(args))
    blockers = [r for r in results
                if r["state"] == "OPEN" and args.kind in r["blocks"]]
    if not blockers:
        return 0
    for r in blockers:
        print(f"{r['id']}: {r['owner_words']}")
    return 1


def _cmd_lift(args) -> int:
    quote = args.owner_words
    if not quote or not quote.strip():
        _emit_error("lift: --owner-words must be a non-empty quote of the owner")
        return 2
    day = args.date if args.date else date.today().isoformat()
    if _try_date(day) is None:
        _emit_error(
            f"lift: --date must be an ISO date (YYYY-MM-DD), got {args.date!r}")
        return 2
    try:
        doc = _load_document(args.register)
    except ConditionsError as exc:
        _emit_error(str(exc))
        return 2
    target = next((c for c in doc["conditions"] if c["id"] == args.id), None)
    if target is None:
        _emit_error(f"lift: unknown condition id {args.id!r}")
        return 2
    target["lifted_by"] = {"owner_words": quote, "date": day}
    _write_document_atomic(Path(args.register), doc)
    print(f"lifted {args.id} (owner quote recorded for {day})")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="owner_conditions",
        description="Owner-conditions gate: code-checked holds, not memory. "
                    "See .subagent/SPEC-owner-conditions.md.",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_check = sub.add_parser(
        "check", help="run all checks; one line per condition; exit 0 none OPEN, "
                      "1 any OPEN, 2 bad register")
    p_check.add_argument("--register", default=str(DEFAULT_REGISTER),
                         help=f"register path (default: {DEFAULT_REGISTER})")
    p_check.add_argument("--json", action="store_true",
                         help='print {"conditions":[...]} instead of text lines')
    p_check.add_argument("--cwd", default=None,
                         help="working directory for checks (default: repo root "
                              "of the register's directory)")
    p_check.set_defaults(func=_cmd_check)

    p_allows = sub.add_parser(
        "allows", help="exit 0 if no OPEN condition blocks KIND, else 1 with the "
                       "blocking ids and their owner_words; 2 on a bad register")
    p_allows.add_argument("kind", help="work kind to test, e.g. v2")
    p_allows.add_argument("--register", default=str(DEFAULT_REGISTER),
                          help=f"register path (default: {DEFAULT_REGISTER})")
    p_allows.add_argument("--cwd", default=None,
                          help="working directory for checks (default: repo root "
                               "of the register's directory)")
    p_allows.set_defaults(func=_cmd_allows)

    p_lift = sub.add_parser(
        "lift", help="record lifted_by for ID atomically; never edits checks or "
                     "blocks; refuses an empty quote or unknown id (exit 2)")
    p_lift.add_argument("id", help="condition id to lift")
    p_lift.add_argument("--owner-words", required=True,
                        help='the owner\'s quote lifting the condition (non-empty)')
    p_lift.add_argument("--date", default=None,
                        help="lift date YYYY-MM-DD (default: today)")
    p_lift.add_argument("--register", default=str(DEFAULT_REGISTER),
                        help=f"register path (default: {DEFAULT_REGISTER})")
    p_lift.set_defaults(func=_cmd_lift)

    return parser


def main(argv=None) -> int:
    args = build_parser().parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
