"""Join subagent child runs to the parent Claude Code turns that issued them, and price both.

For every child run recorded in a subagent trace file, this computes:
  - counterfactual_usd: the child's tokens priced at a Claude model (default claude-opus-5),
    i.e. what the same work would have cost had the parent done it on Claude;
  - parent_usd: what the parent's own delegating turns cost (the Claude messages that
    issued delegate/await/cancel/... calls for that run);
  - provider_usd: what the provider actually charged, when pricing.toml knows it;
  - net_saving_usd = counterfactual_usd - parent_usd - provider_usd.

Run:  uv run --group report python -m subagent.telemetry.cost --out ./cost-out
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import re
import sys
import tomllib
from collections import defaultdict
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from ..amounts import checked_signed_sum, checked_sum, read_amount, read_part, signed_difference

HOME = Path.home()
DEFAULT_TRACES = [
    HOME / ".glm-subagent/sessions/trace.jsonl",
    HOME / ".deepseek-subagent/sessions/trace.jsonl",
    HOME / ".qwen-subagent/sessions/trace.jsonl",
    HOME / ".subagent-mcp/sessions/trace.jsonl",
]
DEFAULT_TRANSCRIPTS = HOME / ".claude/projects"
# The default pricing data ships with the package.
DEFAULT_PRICING = Path(__file__).resolve().parents[1] / "pricing.toml"

# Trace directory name -> lane, for schema 1/2 records that carry no "lane" field.
TRACE_SOURCE_LANE = {
    "glm-subagent": "glm",
    "deepseek-subagent": "deepseek",
    "qwen-subagent": "gpubox",
}
# MCP server name in a parent tool call -> lane. "subagent" is multi-lane: lane comes
# from the tool result, or from the runs recorded in the subagent-mcp trace.
SERVER_LANE = {
    "glm-subagent": "glm",
    "deepseek-subagent": "deepseek",
    "qwen-subagent": "gpubox",
    "subagent": None,
}
SERVER_SOURCE = {
    "glm-subagent": "glm-subagent",
    "deepseek-subagent": "deepseek-subagent",
    "qwen-subagent": "qwen-subagent",
    "subagent": "subagent-mcp",
}
TOOL_RE = re.compile(r"^mcp__(glm-subagent|deepseek-subagent|qwen-subagent|subagent)__(\w+)$")
TOOL_USE_ID_RE = re.compile(r'"tool_use_id"\s*:\s*"([^"]+)"')
RUN_ID_RE = re.compile(r"^run-[0-9a-zA-Z]+$")
M = 1_000_000


# --------------------------------------------------------------------------- pricing


def _num(v):
    """A pricing value, or None when unknown or rejected (see `amounts.read_amount`)."""
    return read_amount(v)


def _knob(table: Mapping[str, Any], key: str, default: float) -> float | None:
    """A multiplier: the default when absent or None, else the validated value."""
    raw = table.get(key)
    return default if raw is None else read_amount(raw)


class Pricing:
    def __init__(self, data: dict, counterfactual: str | None = None):
        mult = data.get("cache_multipliers", {})
        self.w5 = _knob(mult, "cache_write_5m", 1.25)
        self.w1h = _knob(mult, "cache_write_1h", 2.0)
        self.read = _knob(mult, "cache_read", 0.1)
        self.models = data.get("models", {})
        self.providers = data.get("provider", {})
        self.counterfactual = (
            counterfactual
            or data.get("counterfactual_model")
            or data.get("counterfactual")
            or "claude-opus-5"
        )
        # A Pricing built from an empty [pricing] table (or a config with no
        # [pricing] at all) prices nothing, and must still exist: Agent._finish
        # builds one on every run. Only a configured table whose counterfactual
        # model is missing is an error.
        if self.models and self.resolve(self.counterfactual) is None:
            raise SystemExit(f"counterfactual model {self.counterfactual!r} not in pricing")

    @classmethod
    def from_settings(cls, settings) -> Pricing:
        """Pricing from parsed Settings: the [pricing] table (config uses the
        `counterfactual` key; pricing.toml the older `counterfactual_model`)."""
        return cls(dict(settings.pricing))

    def resolve(self, model: str | None) -> str | None:
        """Map a model string (possibly with a [1m] suffix or date) to a priced model."""
        if not model:
            return None
        m = re.sub(r"\[.*?\]$", "", model.strip())
        if m in self.models:
            return m
        base = re.sub(r"-\d{8}$", "", m)
        return base if base in self.models else None

    def _spec(self, model: str):
        """(input, output, cache-read multiplier, tier) with every value validated, or
        None when any rate of the model is rejected: such a model is unpriced, never
        priced at 0, at the short rates or at another tier. tier is None or
        (threshold, long_input, long_output)."""
        spec = self.models[model]
        inp = read_amount(spec.get("input"))
        out = read_amount(spec.get("output"))
        read_mult = _knob(spec, "cache_read_multiplier", self.read)
        if None in (inp, out, read_mult):
            return None
        tier = None
        if spec.get("long_prompt_threshold") is not None:
            tier = tuple(
                read_amount(spec.get(k))
                for k in ("long_prompt_threshold", "long_input", "long_output")
            )
            if None in tier:
                return None
        return inp, out, read_mult, tier

    def rates(self, model: str) -> tuple[float, float, float] | None:
        spec = self._spec(model)
        if spec is None:
            return None
        inp, out, read_mult, _ = spec
        return inp, out, inp * read_mult

    def tier(self, model: str) -> tuple[float, float, float] | None:
        """(threshold, long_input, long_output) for a model with a long-prompt tier."""
        spec = self._spec(model)
        return None if spec is None else spec[3]

    def _write_mults(self) -> tuple[float, float] | None:
        return None if None in (self.w5, self.w1h) else (self.w5, self.w1h)

    def usd_message(
        self, model, input_t, output_t, cache_read_t, write_5m_t, write_1h_t
    ) -> float | None:
        """USD for one API message: a tiered model is priced whole at the long rates
        when this message's prompt (input + cache read + cache write) exceeds the threshold.
        None when a rate of the model is rejected."""
        spec = self._spec(model)
        mults = self._write_mults()
        if spec is None or mults is None:
            return None
        inp, out, read_mult, tier = spec
        prompt = input_t + cache_read_t + write_5m_t + write_1h_t
        if tier is None or prompt <= tier[0]:
            return self.usd(model, input_t, output_t, cache_read_t, write_5m_t, write_1h_t)
        _, long_in, long_out = tier
        return (
            input_t * long_in
            + output_t * long_out
            + cache_read_t * long_in * read_mult
            + write_5m_t * long_in * mults[0]
            + write_1h_t * long_in * mults[1]
        ) / M

    def usd_aggregate(
        self, model, input_t, output_t, cache_read_t, write_5m_t, write_1h_t
    ) -> float | None:
        """USD for tokens summed over many API calls. A tiered model whose aggregate prompt
        exceeds the threshold is unpriced (None): no single call's prompt size is known.
        A model with a rejected rate is unpriced too."""
        spec = self._spec(model)
        if spec is None:
            return None
        tier = spec[3]
        if tier is not None and input_t + cache_read_t + write_5m_t + write_1h_t > tier[0]:
            return None
        return self.usd(model, input_t, output_t, cache_read_t, write_5m_t, write_1h_t)

    def usd(self, model, input_t, output_t, cache_read_t, write_5m_t, write_1h_t) -> float | None:
        rates = self.rates(model)
        mults = self._write_mults()
        if rates is None or mults is None:
            return None
        inp, out, read = rates
        return read_amount(
            (
                input_t * inp
                + output_t * out
                + cache_read_t * read
                + write_5m_t * inp * mults[0]
                + write_1h_t * inp * mults[1]
            )
            / M
        )


def load_pricing(path: Path, counterfactual: str | None) -> Pricing:
    with open(path, "rb") as fh:
        return Pricing(tomllib.load(fh), counterfactual)


# --------------------------------------------------------------------------- run-end pricing


def _tokens(usage: Any, key: str) -> int | None:
    """One token count from a Usage object or a usage dict: 0 when absent or None,
    None (unknown) when present but rejected."""
    if not isinstance(usage, dict):
        usage = {key: getattr(usage, key, None)}
    value = read_part(usage, key)
    return None if value is None else int(value)


def _peak_note(ts: float, offpeak: Any) -> str | None:
    """'peak'/'offpeak' for a timestamp, given `offpeak_hours_utc = [start, end]`.

    Whole hours, half-open `[start, end)`; `end` may wrap past midnight. The
    rates themselves are unchanged: this only labels the run.
    """
    if not isinstance(offpeak, (list, tuple)) or len(offpeak) != 2:
        return None
    try:
        start, end = int(offpeak[0]), int(offpeak[1])
        hour = dt.datetime.fromtimestamp(ts, dt.UTC).hour
    except (TypeError, ValueError, OSError):
        return None
    off = start <= hour < end if start < end else (hour >= start or hour < end)
    return "offpeak" if off else "peak"


# COST-OFFPEAK: the built-in peak window — Monday to Friday, UTC, hours
# [01:00, 04:00) and [06:00, 10:00). Everything else is off-peak: all other
# weekday hours and all of Saturday and Sunday. It applies whenever a
# provider's pricing table carries `offpeak_multiplier`; boundaries are exact.
_PEAK_WINDOWS = ((1, 4), (6, 10))


def _offpeak_multiplier(raw: Any) -> float | None:
    """The `offpeak_multiplier` value: a real number with 0 < m <= 1, or None
    when it is present but invalid (above 1, NaN, inf, 0, negative, a bool, a
    string, None). An invalid multiplier leaves the run unpriced — never 0,
    never the unmultiplied price."""
    if isinstance(raw, bool) or not isinstance(raw, (int, float)):
        return None
    f = read_amount(raw)
    if f is None or f <= 0 or f > 1:
        return None
    return f


def _utc_when(ts: Any) -> dt.datetime | None:
    """`ts` as an aware UTC datetime, or None when it is unusable: missing,
    unparsable, non-finite, or naive (an ISO string or datetime with no zone —
    a naive value has no defensible UTC hour, so it is never priced off-peak).
    An epoch number, an aware datetime, or an ISO string with `Z` or an offset
    is converted to UTC; the host timezone never matters."""
    if isinstance(ts, dt.datetime):
        when = ts
    elif isinstance(ts, str):
        try:
            when = dt.datetime.fromisoformat(ts.replace("Z", "+00:00"))
        except ValueError:
            return None
    elif isinstance(ts, (int, float)) and not isinstance(ts, bool):
        try:
            return dt.datetime.fromtimestamp(ts, dt.UTC)
        except (TypeError, ValueError, OSError, OverflowError):
            return None
    else:
        return None
    if when.tzinfo is None or when.tzinfo.utcoffset(when) is None:
        return None  # naive: unusable as a UTC hour
    return when.astimezone(dt.UTC)


def _builtin_peak(ts: Any) -> bool | None:
    """True/False when `ts` falls in the built-in peak window (Mon-Fri UTC,
    hours [01,04) and [06,10)), else None when `ts` is unusable. The weekday is
    the UTC weekday of the timestamp."""
    when = _utc_when(ts)
    if when is None:
        return None
    return when.weekday() < 5 and any(lo <= when.hour < hi for lo, hi in _PEAK_WINDOWS)


def price_run(usage, credits, provider_cfg, pricing, ts) -> dict[str, Any]:
    """Price one finished run in-process, at run end.

    Returns {"provider_usd", "counterfactual_usd", "kind", "note"}. per_token
    uses the configured rates: the timestamp labels peak/offpeak when the
    provider declares `offpeak_hours_utc`, and when it declares
    `offpeak_multiplier` (valid only for 0 < m <= 1) the built-in peak window
    prices the run's END (`ts`) — an off-peak end costs the multiplier, a
    present-but-invalid multiplier leaves the run unpriced, and an unusable
    `ts` (missing, unparsable or naive) is priced at the flat peak rate.
    counterfactual_usd is never
    multiplied, and the other kinds ignore the key. credits are priced at
    `usd_per_credit`; local at `usd`; a known flat_plan fee is spread at report
    time, while an absent monthly price stays unknown.
    """
    spec = provider_cfg.pricing
    kind = spec.kind
    values = spec.values
    provider_usd = None
    note = None

    cf = pricing.resolve(pricing.counterfactual)
    toks = {k: _tokens(usage, k) for k in ("input", "output", "cache_read", "cache_write")}
    known = None not in toks.values()
    counterfactual = (
        (
            pricing.usd_aggregate(
                cf, toks["input"], toks["output"], toks["cache_read"], toks["cache_write"], 0
            )
            if known
            else None
        )
        if cf
        else 0.0
    )

    if kind == "per_token":
        rin = _num(values.get("input"))
        rout = _num(values.get("output"))
        rread = _num(values.get("cache_read"))
        if None not in (rin, rout, rread) and known:
            provider_usd = read_amount(
                (
                    (toks["input"] + toks["cache_write"]) * rin
                    + toks["output"] * rout
                    + toks["cache_read"] * rread
                )
                / M
            )
        note = _peak_note(ts, values.get("offpeak_hours_utc"))
        if "offpeak_multiplier" in values:
            # The run is priced wholly by its end: no split across a window edge.
            mult = _offpeak_multiplier(values["offpeak_multiplier"])
            if mult is None:
                # Present but invalid: unknown, never 0 and never the
                # unmultiplied price — an unusable `ts` does not rescue it.
                provider_usd = None
            else:
                peak = _builtin_peak(ts)
                if peak is None:
                    # Unusable end timestamp: the flat (peak) price applies.
                    peak = True
                elif not peak and provider_usd is not None:
                    provider_usd = read_amount(provider_usd * mult)
                if note is None:
                    note = "peak" if peak else "offpeak"
    elif kind == "credits":
        rate = _num(values.get("usd_per_credit"))
        # absent credits are not a cost; a present but rejected value is unknown
        amount = read_amount(credits)
        if rate is not None and amount is not None:
            provider_usd = read_amount(amount * rate)
    elif kind == "local":
        provider_usd = _num(values.get("usd"))
    elif kind == "flat_plan":
        provider_usd = None
        note = (
            "subscription plan; cash price unknown"
            if _num(values.get("monthly_usd")) is None
            else "spread at report time"
        )

    return {
        "provider_usd": provider_usd,
        "counterfactual_usd": counterfactual,
        "kind": kind,
        "note": note,
    }


# --------------------------------------------------------------------------- traces


def _source_of(path: Path) -> str:
    s = str(path)
    for name in ("glm-subagent", "deepseek-subagent", "qwen-subagent", "subagent-mcp"):
        if name in s:
            return name
    return path.parent.name


def recorded_verdict(record: Mapping[str, Any], legacy: bool | None) -> bool | None:
    """Prefer the overall acceptance verdict to a legacy primary command result."""
    extra = record.get("extra")
    if isinstance(extra, Mapping) and "verified" in extra:
        return extra["verified"] is True
    return legacy


def read_traces(paths: list[Path]) -> list[dict]:
    runs = []
    for path in paths:
        if not path.is_file():
            print(f"skip missing trace: {path}", file=sys.stderr)
            continue
        source = _source_of(path)
        with open(path, encoding="utf-8", errors="replace") as fh:
            for line in fh:
                if '"run"' not in line:
                    continue
                try:
                    r = json.loads(line)
                except ValueError:
                    continue
                if not isinstance(r, dict) or r.get("kind") != "run":
                    continue
                u = r.get("usage") or {}
                counts = {
                    k: read_part(u, k) for k in ("input", "output", "cache_read", "cache_write")
                }
                ver = r.get("verification")
                lane = r.get("lane") or TRACE_SOURCE_LANE.get(source)
                runs.append(
                    {
                        "lane": lane,
                        "provider": r.get("provider"),
                        "source": source,
                        "schema": r.get("schema"),
                        "model": r.get("model"),
                        "run_id": r.get("run_id"),
                        "agent_id": r.get("agent_id"),
                        "session_id": r.get("session_id"),
                        "ts": r.get("ts"),
                        "state": r.get("state"),
                        "finish_reason": r.get("finish_reason"),
                        "elapsed_seconds": r.get("elapsed_seconds"),
                        "verification_passed": recorded_verdict(
                            r, ver.get("passed") if isinstance(ver, dict) else None
                        ),
                        "error": r.get("error"),
                        **{k: 0 if v is None else int(v) for k, v in counts.items()},
                        "usage_invalid": None in counts.values(),
                        **({"native_usage": True, "cash_usd": read_amount(r.get("cash_usd"))}
                           if r.get("native_usage") else {}),
                    }
                )
    counts = defaultdict(int)
    for r in runs:
        counts[(r["lane"], r["run_id"])] += 1
    for i, r in enumerate(runs):
        r["idx"] = i
        r["duplicate_run_id"] = counts[(r["lane"], r["run_id"])] > 1
    return runs


# --------------------------------------------------------------------------- transcripts


def _iso_to_epoch(ts) -> float | None:
    if not isinstance(ts, str):
        return None
    try:
        return dt.datetime.fromisoformat(ts.replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


def _result_text(content) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "\n".join(
            b.get("text", "") for b in content if isinstance(b, dict) and b.get("type") == "text"
        )
    return ""


def _parse_json_obj(text: str) -> dict | None:
    text = text.strip()
    if not text.startswith("{"):
        return None
    try:
        obj = json.loads(text)
    except ValueError:
        return None
    return obj if isinstance(obj, dict) else None


def iter_transcripts(root: Path):
    for dirpath, _dirs, files in os.walk(root):
        for f in files:
            if f.endswith(".jsonl"):
                yield Path(dirpath) / f


def scan_transcripts(root: Path) -> tuple[dict, dict]:
    """Return (calls, messages).

    calls: tool_use_id -> {server, tool, input, msg_id, session_id, project, ts, result}
    messages: message.id -> {model, usage}  (each message.id counted once)
    """
    calls: dict[str, dict] = {}
    messages: dict[str, dict] = {}
    for path in iter_transcripts(root):
        project = path.relative_to(root).parts[0] if path != root else ""
        try:
            fh = open(path, encoding="utf-8", errors="replace")  # noqa: SIM115
        except OSError:
            continue
        with fh:
            for line in fh:
                has_use = "subagent__" in line
                has_result = "tool_result" in line
                if not (has_use or has_result):
                    continue
                if not has_use:
                    # Cheap pre-filter: parse a result line only if it answers a call we hold.
                    ids = TOOL_USE_ID_RE.findall(line)
                    if not any(i in calls for i in ids):
                        continue
                try:
                    rec = json.loads(line)
                except ValueError:
                    continue
                if not isinstance(rec, dict):
                    continue
                msg = rec.get("message")
                if not isinstance(msg, dict):
                    continue
                content = msg.get("content")
                if not isinstance(content, list):
                    continue
                for block in content:
                    if not isinstance(block, dict):
                        continue
                    btype = block.get("type")
                    if btype == "tool_use":
                        m = TOOL_RE.match(block.get("name") or "")
                        if not m or not block.get("id"):
                            continue
                        tid = block["id"]
                        mid = msg.get("id") or f"noid:{tid}"
                        if mid not in messages:
                            messages[mid] = {
                                "model": msg.get("model"),
                                "usage": msg.get("usage") or {},
                            }
                        if tid in calls:
                            continue  # repeated line
                        calls[tid] = {
                            "server": m.group(1),
                            "tool": m.group(2),
                            "input": block.get("input")
                            if isinstance(block.get("input"), dict)
                            else {},
                            "msg_id": mid,
                            "session_id": rec.get("sessionId"),
                            "project": project,
                            "ts": _iso_to_epoch(rec.get("timestamp")),
                            "result": None,
                        }
                    elif btype == "tool_result":
                        tid = block.get("tool_use_id")
                        call = calls.get(tid)
                        if call is None or call["result"] is not None:
                            continue
                        call["result"] = _parse_json_obj(_result_text(block.get("content"))) or {}
    return calls, messages


# --------------------------------------------------------------------------- join


def _pick_run(candidates: list[dict], call_ts: float | None) -> dict:
    """Among runs sharing (lane, run_id), take the one whose [start, end] is nearest the call."""
    if len(candidates) == 1 or call_ts is None:
        return candidates[0]

    def distance(r):
        end = r["ts"] or 0.0
        start = end - float(r["elapsed_seconds"] or 0.0)
        return max(0.0, start - call_ts, call_ts - end)

    return min(candidates, key=distance)


def join(runs: list[dict], calls: dict) -> dict[int, list[str]]:
    """Map run idx -> list of tool_use ids that referenced it."""
    by_lane_run: dict[tuple, list[dict]] = defaultdict(list)
    by_source_run: dict[tuple, list[dict]] = defaultdict(list)
    for r in runs:
        by_lane_run[(r["lane"], r["run_id"])].append(r)
        by_source_run[(r["source"], r["run_id"])].append(r)

    linked: dict[int, list[str]] = defaultdict(list)
    last_run_for_agent: dict[tuple, str] = {}
    for tid, c in sorted(calls.items(), key=lambda kv: (kv[1]["ts"] or 0, kv[0])):
        res = c["result"] or {}
        inp = c["input"]
        run_id = res.get("run_id") or inp.get("run_id")
        agent_id = res.get("agent_id") or inp.get("agent_id")
        agent_key = (c["session_id"], c["server"], agent_id)
        if not (isinstance(run_id, str) and RUN_ID_RE.match(run_id)):
            run_id = last_run_for_agent.get(agent_key) if agent_id else None
        if not run_id:
            continue
        if agent_id:
            last_run_for_agent[agent_key] = run_id
        lane = res.get("lane") or SERVER_LANE[c["server"]]
        if lane:
            cands = by_lane_run.get((lane, run_id))
        else:
            cands = by_source_run.get((SERVER_SOURCE[c["server"]], run_id))
        if not cands:
            continue
        linked[_pick_run(cands, c["ts"])["idx"]].append(tid)
    return linked


# --------------------------------------------------------------------------- costing


def message_usd(pricing: Pricing, msg: dict) -> tuple[float | None, bool]:
    """Price one parent message by its own model. Returns (usd, unknown_model)."""
    model = pricing.resolve(msg.get("model"))
    unknown = model is None
    if unknown:
        model = pricing.resolve(pricing.counterfactual)
    u = msg.get("usage") or {}
    split = u.get("cache_creation") if isinstance(u.get("cache_creation"), dict) else {}
    parts = [
        read_part(u, "cache_creation_input_tokens"),
        read_part(split, "ephemeral_1h_input_tokens"),
        read_part(split, "ephemeral_5m_input_tokens"),
        read_part(u, "input_tokens"),
        read_part(u, "output_tokens"),
        read_part(u, "cache_read_input_tokens"),
    ]
    if None in parts:
        return None, unknown
    cc_total, w1h, w5, inp, outp, cread = (int(x) for x in parts)
    if w1h + w5 != cc_total:
        # No split (or an inconsistent one): whatever is unaccounted is billed as 5m writes.
        w5 = max(cc_total - w1h, 0)
    usd = pricing.usd_message(model, inp, outp, cread, w5, w1h)
    return usd, unknown


def provider_costs(
    pricing: Pricing | None,
    runs: list[dict],
    specs: Mapping[str, Mapping[str, Any]] | None = None,
) -> None:
    """Price every run's provider cost in place, month by month.

    The spec for a run's lane comes from `specs` (provider name -> its
    `[providers.<n>.pricing]` values, as `report._specs` builds them); the
    legacy `Pricing.providers` table is only the fallback. Spreading a flat
    plan needs no counterfactual rates, so a `Pricing` that failed to build
    must not stop it: pass the config's PricingSpec values and `pricing=None`.
    """
    lookup: Mapping[str, Any] = specs if specs is not None else (
        pricing.providers if pricing is not None else {}
    )
    month_counts: dict[tuple, int] = defaultdict(int)

    def month(r):
        return dt.datetime.fromtimestamp(r["ts"] or 0, dt.UTC).strftime("%Y-%m")

    for r in runs:
        if not r.get("native_usage"):
            month_counts[(r["lane"], month(r))] += 1
    for r in runs:
        if r.get("native_usage"):
            r["provider_usd"] = read_amount(r.get("cash_usd"))
            continue
        recorded = r.get("cost")
        run_end = _num(recorded.get("provider_usd")) if isinstance(recorded, dict) else None
        if run_end is not None:
            # A recorded run-end price is kept as is, never multiplied again.
            r["provider_usd"] = run_end
            continue
        spec = lookup.get(r["lane"])
        cost = None
        if spec:
            kind = spec.get("kind")
            if kind == "local":
                cost = _num(spec.get("usd"))
            elif kind == "flat_plan":
                monthly = _num(spec.get("monthly_usd"))
                if monthly is not None:
                    cost = read_amount(monthly / month_counts[(r["lane"], month(r))])
            elif kind == "per_token":
                rin, rout, rread = (_num(spec.get(k)) for k in ("input", "output", "cache_read"))
                if None not in (rin, rout, rread) and not r.get("usage_invalid"):
                    cost = read_amount(
                        (
                            (r["input"] + r["cache_write"]) * rin
                            + r["output"] * rout
                            + r["cache_read"] * rread
                        )
                        / M
                    )
                    if "offpeak_multiplier" in spec:
                        # The same rule as price_run, by the record's end `ts`:
                        # an off-peak record costs the multiplier, a
                        # present-but-invalid multiplier leaves the record
                        # unpriced, and an unusable `ts` is priced at peak.
                        mult = _offpeak_multiplier(spec["offpeak_multiplier"])
                        if mult is None:
                            cost = None
                        else:
                            peak = _builtin_peak(r["ts"])
                            if peak is None:
                                peak = True  # unusable ts: the flat price applies
                            elif not peak and cost is not None:
                                cost = read_amount(cost * mult)
        r["provider_usd"] = cost


def build_rows(pricing: Pricing, runs, calls, messages, linked) -> list[dict]:
    cf = pricing.resolve(pricing.counterfactual)
    msg_cache: dict[str, tuple[float, bool]] = {}
    provider_costs(pricing, runs)
    # A parent message can issue calls for several runs (e.g. two awaits in one turn).
    # Its cost is split evenly across those runs so lane totals do not double count.
    msg_runs: dict[str, set[int]] = defaultdict(set)
    for idx, tids in linked.items():
        for t in tids:
            msg_runs[calls[t]["msg_id"]].add(idx)
    rows = []
    for r in runs:
        tids = linked.get(r["idx"], [])
        mids = []
        for t in tids:
            if calls[t]["msg_id"] not in mids:
                mids.append(calls[t]["msg_id"])
        shares: list[float | None] = []
        unsplit: list[float | None] = []
        unknown_model = False
        for mid in mids:
            if mid not in msg_cache:
                msg_cache[mid] = message_usd(pricing, messages[mid])
            usd, unk = msg_cache[mid]
            shares.append(None if usd is None else usd / len(msg_runs[mid]))
            unsplit.append(usd)
            unknown_model |= unk
        parent_usd = checked_sum(shares)
        parent_usd_unsplit = checked_sum(unsplit)
        first = min((calls[t] for t in tids), key=lambda c: c["ts"] or 0, default=None)
        counterfactual = (
            None if r.get("usage_invalid") else pricing.usd_aggregate(
                cf, r["input"], r["output"], r["cache_read"], r["cache_write"], 0
            )
        )
        prov = r["provider_usd"]
        excl = (
            None if counterfactual is None or parent_usd is None
            else signed_difference(counterfactual, parent_usd)
        )
        rows.append(
            {
                "lane": r["lane"],
                "model": r["model"],
                "run_id": r["run_id"],
                "agent_id": r["agent_id"],
                "session_id": r["session_id"],
                "source": r["source"],
                "ts": r["ts"],
                "state": r["state"],
                "finish_reason": r["finish_reason"],
                "elapsed_seconds": r["elapsed_seconds"],
                "verification_passed": r["verification_passed"],
                "error": None if r["error"] is None else str(r["error"]),
                "input": r["input"],
                "output": r["output"],
                "cache_read": r["cache_read"],
                "cache_write": r["cache_write"],
                "usage_invalid": bool(r.get("usage_invalid")),
                "counterfactual_usd": counterfactual,
                "provider_usd": prov,
                "parent_session_id": first["session_id"] if first else None,
                "parent_project": first["project"] if first else None,
                "parent_calls": len(tids),
                "parent_messages": len(mids),
                "parent_usd": parent_usd,
                "parent_usd_unsplit": parent_usd_unsplit,
                "parent_shared_messages": sum(1 for m in mids if len(msg_runs[m]) > 1),
                "parent_unknown_model": unknown_model,
                "net_saving_usd": signed_difference(excl, prov),
                "net_saving_usd_excl_provider": excl,
                "duplicate_run_id": r["duplicate_run_id"],
            }
        )
    return rows


def _is_refusal(row) -> bool:
    if row.get("usage_invalid"):
        return False  # a rejected token value is unknown, not zero
    return row["state"] == "failed" and not (
        row["input"] or row["output"] or row["cache_read"] or row["cache_write"]
    )


_COUNT_COLUMNS = ("input", "output", "cache_read", "cache_write")


def _child_total(rows) -> int | None:
    """Sum of the four count columns over run rows; None when any run's usage was rejected."""
    if any(r.get("usage_invalid") for r in rows):
        return None
    return sum(r[k] for r in rows for k in _COUNT_COLUMNS)


def _sum_or_null(values):
    return checked_sum(values)


def lane_rows(rows: list[dict]) -> list[dict]:
    groups: dict[str, list[dict]] = defaultdict(list)
    for r in rows:
        groups[r["lane"] or "?"].append(r)
    out = []
    for lane in sorted(groups):
        g = groups[lane]
        n = len(g)
        passed = sum(1 for r in g if r["verification_passed"] is True)
        out.append(
            {
                "lane": lane,
                "runs": n,
                "verified_passed": passed,
                "verified_rate": passed / n if n else None,
                "refusals": sum(1 for r in g if _is_refusal(r)),
                "child_tokens": _child_total(g),
                "counterfactual_usd": _sum_or_null([r["counterfactual_usd"] for r in g]),
                "parent_usd": checked_sum(r["parent_usd"] for r in g),
                "provider_usd": _sum_or_null([r["provider_usd"] for r in g]),
                "net_saving_usd": checked_signed_sum([r["net_saving_usd"] for r in g]),
                "net_saving_usd_excl_provider": checked_signed_sum(
                    [r["net_saving_usd_excl_provider"] for r in g]
                ),
                "joined_fraction": sum(1 for r in g if r["parent_calls"] > 0) / n if n else None,
            }
        )
    return out


# --------------------------------------------------------------------------- output


def _fmt(v, kind):
    if v is None:
        return "unpriced" if kind == "usd_unpriced" else "null"
    if kind == "usd_unpriced":
        kind = "usd"
    if kind == "usd":
        return f"{v:,.2f}"
    if kind == "pct":
        return f"{v * 100:.0f}%"
    if kind == "int":
        return f"{v:,}"
    return str(v)


def print_table(lanes: list[dict], out=sys.stdout) -> None:
    cols = [
        ("lane", "lane", "str"),
        ("runs", "runs", "int"),
        ("verified_passed", "passed", "int"),
        ("verified_rate", "pass%", "pct"),
        ("refusals", "refused", "int"),
        ("child_tokens", "child_tok", "int"),
        ("counterfactual_usd", "cf_usd", "usd_unpriced"),
        ("parent_usd", "parent_usd", "usd"),
        ("provider_usd", "prov_usd", "usd"),
        ("net_saving_usd", "net_usd", "usd"),
        ("net_saving_usd_excl_provider", "net_excl_prov", "usd_unpriced"),
        ("joined_fraction", "joined", "pct"),
    ]
    body = [[_fmt(r[k], kind) for k, _h, kind in cols] for r in lanes]
    widths = [
        max(len(h), *(len(b[i]) for b in body)) if body else len(h)
        for i, (_k, h, _) in enumerate(cols)
    ]
    line = "  ".join(
        h.ljust(w) if i == 0 else h.rjust(w)
        for i, ((_k, h, _), w) in enumerate(zip(cols, widths, strict=True))
    )
    print(line, file=out)
    print("-" * len(line), file=out)
    for b in body:
        print(
            "  ".join(
                v.ljust(w) if i == 0 else v.rjust(w)
                for i, (v, w) in enumerate(zip(b, widths, strict=True))
            ),
            file=out,
        )


def write_outputs(out_dir: Path, rows: list[dict], lanes: list[dict]) -> None:
    import csv

    import pandas as pd

    out_dir.mkdir(parents=True, exist_ok=True)
    runs_df = pd.DataFrame(rows)
    for col in ("provider_usd", "net_saving_usd"):
        runs_df[col] = runs_df[col].astype("Float64") if len(runs_df) else runs_df[col]
    runs_df.to_parquet(out_dir / "runs.parquet", index=False)
    lanes_df = pd.DataFrame(lanes)
    for col in ("provider_usd", "net_saving_usd"):
        if len(lanes_df):
            lanes_df[col] = lanes_df[col].astype("Float64")
    lanes_df.to_parquet(out_dir / "lanes.parquet", index=False)

    fields = [
        "lane",
        "run_id",
        "agent_id",
        "source",
        "model",
        "ts",
        "state",
        "error",
        "duplicate_run_id",
    ]
    with open(out_dir / "unmatched.csv", "w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=fields, extrasaction="ignore")
        w.writeheader()
        for r in rows:
            if r["parent_calls"] == 0:
                w.writerow(r)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    ap.add_argument("--traces", nargs="+", type=Path, default=DEFAULT_TRACES)
    ap.add_argument("--transcripts", type=Path, default=DEFAULT_TRANSCRIPTS)
    ap.add_argument("--pricing", type=Path, default=DEFAULT_PRICING)
    ap.add_argument("--out", type=Path, default=Path("./cost-out"))
    ap.add_argument("--counterfactual", default=None)
    args = ap.parse_args(argv)

    pricing = load_pricing(args.pricing, args.counterfactual)
    runs = read_traces([p.expanduser() for p in args.traces])
    calls, messages = scan_transcripts(args.transcripts.expanduser())
    linked = join(runs, calls)
    rows = build_rows(pricing, runs, calls, messages, linked)
    lanes = lane_rows(rows)
    write_outputs(args.out, rows, lanes)

    print(f"counterfactual model: {pricing.counterfactual}")
    print(
        f"runs: {len(rows)}  parent subagent calls: {len(calls)}  "
        f"unmatched runs: {sum(1 for r in rows if r['parent_calls'] == 0)}  "
        f"duplicate run_ids: {sum(1 for r in rows if r['duplicate_run_id'])}  "
        f"runs with unknown parent model: {sum(1 for r in rows if r['parent_unknown_model'])}"
    )
    print_table(lanes)
    print(f"wrote {args.out}/runs.parquet, lanes.parquet, unmatched.csv")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
