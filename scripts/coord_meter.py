#!/usr/bin/env python3
"""M0 coordination meter: one JSON report of tokens, cost and minutes per role.

Reads Claude Code transcripts under a projects dir (one `<sid>.jsonl` per session
plus `<sid>/subagents/agent-<id>.jsonl` per delegated agent) and counts one API
message per message.id, priced by src/subagent/pricing.toml. Standard library only.
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import re
import sys
import tomllib
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]
try:
    from subagent.amounts import checked_sum, read_amount, read_part
except ImportError:  # run as a bare script from a checkout
    sys.path.insert(0, str(REPO_ROOT / "src"))
    from subagent.amounts import checked_sum, read_amount, read_part
DEFAULT_PRICING = REPO_ROOT / "src" / "subagent" / "pricing.toml"
ACTIVE_GAP_SECONDS = 300.0
DEFAULT_WRITE_5M = 1.25
DEFAULT_WRITE_1H = 2.0
DEFAULT_READ = 0.1
TOKEN_KEYS = ("input", "cache_write", "cache_read", "output", "total")


class _File:
    """One transcript file: path, role, --session position, windowed records.

    A plain class, not @dataclass: the test fixture execs this module without
    registering it in sys.modules, which crashes dataclass processing.
    """

    def __init__(self, path, role, session_index, is_subagent, records) -> None:
        self.path = path
        self.role = role
        self.session_index = session_index
        self.is_subagent = is_subagent
        self.records = records


def _parse_ts(raw: Any) -> dt.datetime | None:
    """Parse an ISO 8601 timestamp; None when absent, naive or malformed."""
    if not isinstance(raw, str):
        return None
    text = raw.strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        when = dt.datetime.fromisoformat(text)
    except ValueError:
        return None
    return when if when.tzinfo is not None else None


def _iso_z(when: dt.datetime) -> str:
    """Format an aware datetime as UTC ISO 8601 with a Z suffix."""
    return when.astimezone(dt.UTC).isoformat().replace("+00:00", "Z")


def _aware_cli(raw: str) -> dt.datetime:
    """argparse type: an ISO 8601 timestamp with a Z suffix or offset (naive is an error)."""
    when = _parse_ts(raw)
    if when is None:
        raise argparse.ArgumentTypeError(
            f"need timezone-aware ISO 8601 (Z or offset), got {raw!r}"
        )
    return when


def _num(value: Any) -> float | None:
    """A pricing value as a finite non-negative float; None when absent or rejected."""
    return read_amount(value)


def _count(holder: Any, key: str) -> int | None:
    """A count field as an int: 0 when absent or None, None when present but rejected."""
    part = read_part(holder, key)
    return None if part is None else int(part)


def _nsum(parts: list[int | None]) -> int | None:
    """Sum of counts; None when any part is unknown."""
    if any(p is None for p in parts):
        return None
    return sum(p for p in parts if p is not None)


def _read_jsonl(path: Path) -> list[tuple[dt.datetime, dict[str, Any]]]:
    """Parse a transcript file into (timestamp, record) pairs, skipping unparsable lines."""
    out: list[tuple[dt.datetime, dict[str, Any]]] = []
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            rec = json.loads(line)
        except ValueError:
            continue
        if not isinstance(rec, dict):
            continue
        ts = _parse_ts(rec.get("timestamp"))
        if ts is not None:
            out.append((ts, rec))
    return out


def _inside(path: Path, root: Path) -> bool:
    """True when path, with symlinks followed, lies within the resolved root."""
    try:
        path.resolve().relative_to(root)
    except (OSError, ValueError, RuntimeError):
        return False
    return True


def _collect_files(projects: Path, sessions: list[str], roles: dict[str, Any]) -> list[_File]:
    """List the session and subagent files, assigning each a role name."""
    agent_to_role: dict[str, str] = {}
    for name, agents in roles.items():
        for agent in [agents] if isinstance(agents, str) else agents:
            agent_to_role[agent] = name
    files: list[_File] = []
    root = projects.resolve()
    for index, sid in enumerate(sessions):
        session_file = projects / f"{sid}.jsonl"
        if session_file.is_file() and _inside(session_file, root):
            session_records = _read_jsonl(session_file)
            files.append(_File(session_file, "coordinator", index, False, session_records))
        subagents = projects / sid / "subagents"
        if subagents.is_dir() and _inside(subagents, root):
            for path in sorted(subagents.glob("agent-*.jsonl")):
                if not path.is_file():
                    print(f"coord_meter: warning: skipping non-regular agent file: {path}",
                          file=sys.stderr)
                    continue
                if not _inside(path, root):
                    continue
                agent = path.name.removeprefix("agent-").removesuffix(".jsonl")
                role = agent_to_role.get(agent, "unassigned")
                files.append(_File(path, role, index, True, _read_jsonl(path)))
    return files


def _message_id(rec: dict[str, Any]) -> str | None:
    """The assistant record's message.id, or None for non-assistant / id-less records."""
    if rec.get("type") != "assistant":
        return None
    message = rec.get("message")
    if isinstance(message, dict) and isinstance(message.get("id"), str):
        return str(message["id"])
    return None


def _usage_of(rec: dict[str, Any]) -> dict[str, Any]:
    """The record's message.usage dict, or an empty one."""
    message = rec.get("message")
    usage = message.get("usage") if isinstance(message, dict) else None
    return usage if isinstance(usage, dict) else {}


def _field_sum(sources: list[dict[str, Any]], key: str, nested: str | None = None) -> int | None:
    """Sum one usage field (optionally inside a nested dict) over the source usages.

    None when any source holds a rejected value for it.
    """
    parts: list[int | None] = []
    for source in sources:
        holder = source
        if nested is not None:
            holder = source.get(nested)
            if not isinstance(holder, dict):
                continue
        parts.append(_count(holder, key))
    return _nsum(parts)


def _usage_counts(usage: dict[str, Any]) -> dict[str, int | None]:
    """Message counts: iterations summed per field when non-empty, else the top-level fields.

    A field is None when any contributing value is rejected.
    """
    iterations = usage.get("iterations")
    if isinstance(iterations, list) and iterations:
        sources = [item for item in iterations if isinstance(item, dict)]
    else:
        sources = [usage]
    cache_write = _field_sum(sources, "cache_creation_input_tokens")
    write_5m = _field_sum(sources, "ephemeral_5m_input_tokens", nested="cache_creation")
    write_1h = _field_sum(sources, "ephemeral_1h_input_tokens", nested="cache_creation")
    if (
        cache_write is not None
        and write_5m is not None
        and write_1h is not None
        and write_5m + write_1h < cache_write  # unattributed remainder prices as 5-minute
    ):
        write_5m += cache_write - write_5m - write_1h
    return {
        "input": _field_sum(sources, "input_tokens"),
        "output": _field_sum(sources, "output_tokens"),
        "cache_read": _field_sum(sources, "cache_read_input_tokens"),
        "cache_write": cache_write,
        "cw5m": write_5m,
        "cw1h": write_1h,
    }


def _price_entry(models: dict[str, Any], model: str) -> dict[str, Any] | None:
    """The [models] entry whose key equals the id, or the id minus a trailing -YYYYMMDD."""
    for cand in (model, re.sub(r"-\d{8}$", "", model)):
        entry = models.get(cand)
        if isinstance(entry, dict):
            return entry
    return None


def _model_usd(model: str, totals: dict[str, int | None], pricing: dict[str, Any],
               long_tier: bool = False) -> float | None:
    """USD for counts of one model; None when the model is unpriced.

    long_tier prices at the entry's long_input / long_output rates (a message above
    long_prompt_threshold); None when the entry has no usable long rates.
    """
    models = pricing.get("models")
    entry = _price_entry(models if isinstance(models, dict) else {}, model)
    if entry is None:
        return None
    rate_in = _num(entry.get("input"))
    rate_out = _num(entry.get("output"))
    if long_tier:
        rate_in = _num(entry.get("long_input"))
        rate_out = _num(entry.get("long_output"))
    if rate_in is None or rate_out is None:
        return None
    if any(totals[k] is None for k in ("input", "output", "cw5m", "cw1h", "cache_read")):
        return None  # a rejected count makes the cost unknown
    mults = pricing.get("cache_multipliers")
    mults = mults if isinstance(mults, dict) else {}
    write_5m = _num(mults.get("cache_write_5m"))
    write_1h = _num(mults.get("cache_write_1h"))
    read = _num(entry.get("cache_read_multiplier"))
    if read is None:
        read = _num(mults.get("cache_read"))
    write_5m = DEFAULT_WRITE_5M if write_5m is None else write_5m
    write_1h = DEFAULT_WRITE_1H if write_1h is None else write_1h
    read = DEFAULT_READ if read is None else read
    try:
        usd = (
            totals["input"] * rate_in
            + totals["output"] * rate_out
            + totals["cw5m"] * rate_in * write_5m
            + totals["cw1h"] * rate_in * write_1h
            + totals["cache_read"] * rate_in * read
        ) / 1_000_000.0
    except OverflowError:
        return None
    return read_amount(usd)


def _message_usd(
    model: str, counts: dict[str, int | None], pricing: dict[str, Any]
) -> float | None:
    """USD for one message, tiered by its own prompt size (input + cache read + cache write)."""
    models = pricing.get("models")
    entry = _price_entry(models if isinstance(models, dict) else {}, model)
    threshold = _num(entry.get("long_prompt_threshold")) if entry is not None else None
    prompt = _nsum([counts["input"], counts["cache_read"], counts["cache_write"]])
    if prompt is None:
        return None  # the tier cannot be chosen from a rejected count
    long_tier = threshold is not None and prompt > threshold
    return _model_usd(model, counts, pricing, long_tier=long_tier)


def _minutes(timestamps: list[dt.datetime]) -> tuple[float, float]:
    """(wall_minutes, active_minutes): span of own records, and gaps of 5 minutes or less."""
    times = sorted(timestamps)
    if len(times) < 2:
        return 0.0, 0.0
    wall = (times[-1] - times[0]).total_seconds() / 60.0
    gaps = ((b - a).total_seconds() for a, b in zip(times, times[1:], strict=False))
    active = sum(gap for gap in gaps if gap <= ACTIVE_GAP_SECONDS) / 60.0
    return wall, active


def _is_human(rec: dict[str, Any]) -> bool:
    """A coordinator-file user record a human typed (see the spec's Minutes section)."""
    if rec.get("type") != "user" or rec.get("userType") != "external":
        return False
    if rec.get("isMeta") or rec.get("isCompactSummary") or rec.get("isSidechain"):
        return False
    message = rec.get("message")
    content = message.get("content") if isinstance(message, dict) else None
    if isinstance(content, str):
        text = content
    elif isinstance(content, list):
        if not all(isinstance(b, dict) and b.get("type") == "text" for b in content):
            return False
        text = "".join(str(b.get("text", "")) for b in content)
    else:
        return False
    return not text.strip().startswith("<")


def meter(
    projects_dir: Path | str,
    sessions: list[str],
    start: dt.datetime,
    end: dt.datetime,
    roles: dict[str, Any],
    pricing: dict[str, Any] | None,
    io_share: bool = False,
) -> dict[str, Any]:
    """Build the report dict for the listed sessions inside the inclusive window.

    `io_share` adds each role's input-plus-output tokens and their share, plus a
    top-level `coordination` block (coordinator plus the `m-*` roles). Without it
    the report is byte-for-byte the M0 shape.
    """
    projects = Path(projects_dir)
    role_map = dict(roles)
    sessions = list(dict.fromkeys(sessions))  # a repeated session counts once
    if pricing is None:
        pricing = tomllib.loads(DEFAULT_PRICING.read_text(encoding="utf-8"))

    files = _collect_files(projects, list(sessions), role_map)
    for file in files:
        file.records = [(ts, rec) for ts, rec in file.records if start <= ts <= end]

    # Ownership: a uuid (and a message.id) belongs to the file whose first record of it
    # has the earliest timestamp; ties break by earlier --session, then file name.
    best_uuid: dict[str, tuple[dt.datetime, int, Path]] = {}
    msg_first: dict[tuple[str, Path], tuple[dt.datetime, int]] = {}
    msg_best: dict[tuple[str, Path], tuple[tuple[bool, int, int], dict[str, Any]]] = {}
    for file in files:
        for ts, rec in file.records:
            uuid = rec.get("uuid")
            if isinstance(uuid, str):
                key = (ts, file.session_index, file.path)
                if uuid not in best_uuid or key < best_uuid[uuid]:
                    best_uuid[uuid] = key
            mid = _message_id(rec)
            if mid is not None:
                stamp = (ts, file.session_index)
                pair = (mid, file.path)
                if pair not in msg_first or stamp < msg_first[pair]:
                    msg_first[pair] = stamp
                counts = _usage_counts(_usage_of(rec))
                known = {k: v or 0 for k, v in counts.items()}
                size = (
                    known["input"] + known["cache_write"] + known["cache_read"]
                    + known["output"],
                    known["output"],
                )
                # a record with a rejected count makes the message unknown, so it always wins
                rank = (any(v is None for v in counts.values()), *size)
                if pair not in msg_best or rank > msg_best[pair][0]:
                    msg_best[pair] = (rank, rec)
    msg_owner: dict[str, tuple[dt.datetime, int, Path]] = {}
    for (mid, path), (ts, index) in msg_first.items():
        key = (ts, index, path)
        if mid not in msg_owner or key < msg_owner[mid]:
            msg_owner[mid] = key
    by_path = {file.path: file for file in files}

    role_names = list(dict.fromkeys(["coordinator", *role_map]))
    if any(file.role == "unassigned" for file in files) and "unassigned" not in role_names:
        role_names.append("unassigned")
    stats: dict[str, dict[str, Any]] = {
        name: {"times": [], "human": 0, "models": {}} for name in role_names
    }

    for file in files:
        own = stats[file.role]
        for ts, rec in file.records:
            uuid = rec.get("uuid")
            if isinstance(uuid, str):
                owner = best_uuid.get(uuid)
                if owner is not None and owner[2] != file.path:
                    continue  # a replayed copy: not an own record
            own["times"].append(ts)
            if not file.is_subagent and _is_human(rec):
                own["human"] += 1

    for (mid, path), (_output, rec) in msg_best.items():
        owner = msg_owner.get(mid)
        if owner is None or owner[2] != path:
            continue  # this file replays the message; its owner counts it
        model_value = _usage_rec_model(rec)
        counts = _usage_counts(_usage_of(rec))
        if model_value == "<synthetic>":
            continue
        io_parts = [counts["input"], counts["cache_write"], counts["cache_read"], counts["output"]]
        if _nsum(io_parts) == 0:  # a rejected count is unknown, never an empty message
            continue
        models = stats[by_path[path].role]["models"]
        totals = models.setdefault(
            model_value,
            {
                "input": 0,
                "cache_write": 0,
                "cache_read": 0,
                "output": 0,
                "cw5m": 0,
                "cw1h": 0,
                "messages": 0,
                "usd": 0.0,
                "unpriced": False,
                "usd_unknown": False,
            },
        )
        message_usd = _message_usd(model_value, counts, pricing)
        if message_usd is None:
            if any(v is None for v in counts.values()):
                totals["usd_unknown"] = True
            else:
                totals["unpriced"] = True
        else:
            totals["usd"] += message_usd
        for key in ("input", "output", "cache_read", "cache_write", "cw5m", "cw1h"):
            totals[key] = _nsum([totals[key], counts[key]])
        totals["messages"] += 1

    blocks: dict[str, Any] = {}
    for name in role_names:
        own = stats[name]
        model_blocks: dict[str, Any] = {}
        role_parts: dict[str, list[int | None]] = {key: [] for key in TOKEN_KEYS}
        prices: list[float | None] = []
        usd_unknown = False
        for model, totals in own["models"].items():
            model_total = _nsum(
                [totals["input"], totals["cache_write"], totals["cache_read"], totals["output"]]
            )
            model_usd = None if totals["unpriced"] else read_amount(totals["usd"])
            if totals["usd_unknown"] or (model_usd is None and not totals["unpriced"]):
                usd_unknown = True
            prices.append(model_usd)
            model_blocks[model] = {
                "input": totals["input"],
                "cache_write": totals["cache_write"],
                "cache_read": totals["cache_read"],
                "output": totals["output"],
                "total": model_total,
                "messages": totals["messages"],
                "usd": None if totals["usd_unknown"] else model_usd,
            }
            for key in ("input", "cache_write", "cache_read", "output"):
                role_parts[key].append(totals[key])
            role_parts["total"].append(model_total)
        role_tokens = {key: _nsum(parts) for key, parts in role_parts.items()}
        wall, active = _minutes(own["times"])
        blocks[name] = {
            "records": len(own["times"]),
            "messages": sum(t["messages"] for t in own["models"].values()),
            "models": model_blocks,
            "tokens": role_tokens,
            "usd": None if usd_unknown else checked_sum(p for p in prices if p is not None),
            "unpriced_models": sorted(
                m for m, t in own["models"].items() if t["unpriced"]
            ),
            "wall_minutes": wall,
            "active_minutes": active,
            "human_messages": own["human"],
        }
    grand_tokens = _nsum([blocks[name]["tokens"]["total"] for name in role_names])
    for name in role_names:
        share = blocks[name]["tokens"]["total"]
        if share is None or grand_tokens is None:
            blocks[name]["share_of_claude_tokens"] = None
        else:
            blocks[name]["share_of_claude_tokens"] = share / grand_tokens if grand_tokens else 0.0

    coordination: dict[str, Any] | None = None
    if io_share:
        for name in role_names:
            tok = blocks[name]["tokens"]
            blocks[name]["io_tokens"] = _nsum([tok["input"], tok["output"]])
        grand_io = _nsum([blocks[name]["io_tokens"] for name in role_names])
        for name in role_names:
            io_tokens = blocks[name]["io_tokens"]
            if io_tokens is None or grand_io is None:
                blocks[name]["share_of_claude_io_tokens"] = None
            else:
                blocks[name]["share_of_claude_io_tokens"] = (
                    io_tokens / grand_io if grand_io else 0.0
                )
        coordination_roles = [
            name for name in role_names if name == "coordinator" or name.startswith("m-")
        ]
        coordination_io = _nsum([blocks[name]["io_tokens"] for name in coordination_roles])
        coordination = {
            "roles": coordination_roles,
            "io_tokens": coordination_io,
            "share_of_claude_io_tokens": (
                None if coordination_io is None or grand_io is None
                else (coordination_io / grand_io if grand_io else 0.0)
            ),
        }

    total_tokens = {
        key: _nsum([block["tokens"][key] for block in blocks.values()]) for key in TOKEN_KEYS
    }
    total_unpriced = sorted({m for b in blocks.values() for m in b["unpriced_models"]})
    out: dict[str, Any] = {
        "window": {"start": _iso_z(start), "end": _iso_z(end)},
        "sessions": list(sessions),
        "roles": blocks,
    }
    if coordination is not None:
        out["coordination"] = coordination
    out["total"] = {
        "tokens": total_tokens,
        "usd": checked_sum(block["usd"] for block in blocks.values()),
        "unpriced_models": total_unpriced,
        "messages": sum(block["messages"] for block in blocks.values()),
    }
    return out


def _usage_rec_model(rec: dict[str, Any]) -> str:
    """The record's message.model as a string ('' when absent)."""
    message = rec.get("message")
    model = message.get("model") if isinstance(message, dict) else None
    return model if isinstance(model, str) else ""


def main(argv: list[str] | None = None) -> int:
    """CLI entry: parse arguments, meter the sessions, print or write the report."""
    parser = argparse.ArgumentParser(
        prog="coord_meter",
        description="Report tokens, cost and minutes per role from Claude Code transcripts.",
    )
    parser.add_argument("--projects-dir", required=True, type=Path)
    parser.add_argument("--session", action="append", required=True)
    parser.add_argument("--start", required=True, type=_aware_cli)
    parser.add_argument("--end", required=True, type=_aware_cli)
    parser.add_argument("--role", action="append", default=[])
    parser.add_argument(
        "--io-share",
        action="store_true",
        help="add input-plus-output tokens and shares, plus a coordination block",
    )
    parser.add_argument("--pricing", type=Path)
    parser.add_argument("--out", type=Path)
    args = parser.parse_args(argv)

    roles: dict[str, list[str]] = {}
    for spec in args.role:
        if "=" not in spec:
            parser.error(f"--role needs NAME=AGENT_ID, got {spec!r}")
        name, agent = spec.split("=", 1)
        roles.setdefault(name, []).append(agent)

    for sid in args.session:
        if sid in ("", ".", "..") or Path(sid).name != sid or "\\" in sid or "/" in sid:
            print(f"coord_meter: invalid --session id (no path parts allowed): {sid!r}",
                  file=sys.stderr)
            return 2

    for sid in args.session:
        session_file = args.projects_dir / f"{sid}.jsonl"
        if not session_file.is_file():
            print(f"coord_meter: missing session file: {session_file}", file=sys.stderr)
            return 2
        if not _inside(session_file, args.projects_dir.resolve()):
            print(f"coord_meter: session file resolves outside --projects-dir: {session_file}",
                  file=sys.stderr)
            return 2
        subagents = args.projects_dir / sid / "subagents"
        if subagents.is_dir() and not _inside(subagents, args.projects_dir.resolve()):
            print(f"coord_meter: subagents dir resolves outside --projects-dir: {subagents}",
                  file=sys.stderr)
            return 2

    pricing: dict[str, Any] | None = None
    if args.pricing is not None:
        try:
            pricing = tomllib.loads(args.pricing.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            print(f"coord_meter: cannot read pricing file {args.pricing}: {exc}", file=sys.stderr)
            return 2

    report = meter(
        args.projects_dir,
        args.session,
        args.start,
        args.end,
        roles,
        pricing,
        io_share=args.io_share,
    )
    text = json.dumps(report, indent=2)
    if args.out is not None:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(text + "\n", encoding="utf-8")
    else:
        print(text)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
