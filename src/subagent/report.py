"""`subagent report`: per-provider and per-delegation tables, and an HTML dashboard.

Reads schema-3 traces (`run`, `hop`, `turn`, `run_summary`, `delegation`) and
prices them with the same rules as `telemetry/cost.py`:

  - `provider_usd` is what the run actually cost. It is taken from the `cost`
    dict the loop wrote at run end (per_token, local, credits). A flat_plan
    subscription is spread at report time: its monthly fee is divided evenly
    over that provider's runs in each UTC month, reusing `provider_costs()`.
  - `counterfactual_usd` is what the same tokens would have cost on the
    counterfactual model, reusing `Pricing.usd()`; when the trace carries no
    `cost`, the `cost.counterfactual_usd` value is used as a fallback.
  - `api_equivalent_usd` prices a subscription provider's tokens at the
    per-token rates listed in `[providers.<n>.pricing.api_equivalent]`, so the
    plan fee is never presented as billed dollars: the column is labelled
    "plan (API-equivalent)".

One allocation policy covers every level, applied here at report time: a
flat-plan month's fee is divided evenly over that provider's runs in the UTC
month, and delegation rows and the bench CSV (`report.worker_usd`) sum those
allocated run costs. A delegation record's own `cost_total.provider_usd` wins
when the loop could price every run at run end; otherwise the spread is used,
falling back to the recorded total shared over the delegation's runs when no
config prices the provider.

The provider table is keyed by provider *name* (`glm`), not by vendor: a run
record tagged with a vendor alias (`zai`) groups under the provider that
declares it, and the vendor is shown as its own column.

`cost` and `delegation` are optional: a trace of bare `run` records still
yields the per-provider table, with null USD columns when nothing prices them.
"""

from __future__ import annotations

import argparse
import csv
import datetime as dt
import json
import math
import sys
from collections import defaultdict
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .amounts import checked_sum, read_amount, read_part, signed_difference
from .config import ConfigError
from .config import load as config_load
from .telemetry.cost import (
    DEFAULT_TRACES,
    M,
    Pricing,
    lane_rows,
    print_table,
    provider_costs,
    recorded_verdict,
)
from .verify import is_noop_verification

TEMPLATE = Path(__file__).with_name("report_template.html")

PROVIDER_FIELDS = [
    "provider", "vendor", "runs", "verified_passed", "verified_rate", "tokens_in", "tokens_out",
    "tokens_cache_read", "tokens_cache_write", "credits", "provider_usd",
    "api_equivalent_usd", "counterfactual_usd", "saving_usd", "wall_p50", "wall_p90",
    "ttft_p50", "rounds_per_delegation", "guard_denials",
]
DELEGATION_FIELDS = [
    "delegation_id", "bench_run_id", "orchestrator", "providers", "status", "rounds",
    "reviews", "tests", "tokens", "provider_usd", "counterfactual_usd", "wall_seconds",
    "verified_pass",
]
_ABSENT = object()


@dataclass
class Report:
    """The tables `build` produces: rich per-provider rows, per-delegation rows,
    and the `cost.py` lane rows the plain text output prints."""

    providers: list[dict[str, Any]]
    delegations: list[dict[str, Any]]
    lanes: list[dict[str, Any]]
    runs: int
    counterfactual: str | None
    plan_price_notes: list[str] = field(default_factory=list)
    run_roles: dict[str, Any] = field(default_factory=dict)


def _num(v: Any) -> float | None:
    """A trace/config amount, or None when unknown (see `amounts.read_amount`)."""
    return read_amount(v)


def _ts(rec: Mapping[str, Any]) -> float | None:
    """A record's epoch timestamp, whether stored as a float or an ISO string.

    None when the timestamp is unusable: missing, unparsable or naive (an ISO
    string or datetime with no zone, so no defensible UTC hour). Pricing reads
    that as peak, never as epoch 0 and never in the host's local time. An ISO
    string with `Z` or an offset is converted to UTC.
    """
    ts = rec.get("ts")
    if isinstance(ts, dt.datetime):
        if ts.tzinfo is None or ts.tzinfo.utcoffset(ts) is None:
            return None
        return ts.astimezone(dt.UTC).timestamp()
    if isinstance(ts, (int, float)):
        return float(ts)
    if isinstance(ts, str):
        try:
            when = dt.datetime.fromisoformat(ts.replace("Z", "+00:00"))
        except ValueError:
            return None
        if when.tzinfo is None or when.tzinfo.utcoffset(when) is None:
            return None  # naive: no defensible UTC hour
        return when.astimezone(dt.UTC).timestamp()
    return None


def _percentile(values: list[Any], p: float) -> float | None:
    """The p-th percentile (0..1) of numeric values, linear-interpolated like numpy."""
    nums = sorted(float(v) for v in values if v is not None)
    if not nums:
        return None
    if len(nums) == 1:
        return nums[0]
    rank = (len(nums) - 1) * p
    lo, hi = math.floor(rank), math.ceil(rank)
    if lo == hi:
        return nums[lo]
    return nums[lo] + (nums[hi] - nums[lo]) * (rank - lo)


def _sum_or_none(values: list[Any]) -> float | None:
    """The sum, or None when any value is unknown (USD never treats null as zero)."""
    return checked_sum(values)


def _count_sum(rows: list[dict[str, Any]], key: str) -> int | None:
    """Sum of one count column over run rows; None when any run's usage was rejected."""
    if any(r.get("usage_invalid") for r in rows):
        return None
    return sum(r[key] for r in rows)


def read_records(paths: list[Path]) -> list[dict[str, Any]]:
    """All `run` and `delegation` records from the given trace files.

    Public because the bench reads its cells' traces with the same reader it
    prices them through (`worker_usd`).
    """
    records: list[dict[str, Any]] = []
    for raw in paths:
        path = Path(raw).expanduser()
        if not path.is_file():
            print(f"skip missing trace: {path}", file=sys.stderr)
            continue
        with open(path, encoding="utf-8", errors="replace") as fh:
            for line in fh:
                line = line.strip()
                if not line:
                    continue
                try:
                    rec = json.loads(line)
                except ValueError:
                    continue
                if isinstance(rec, dict) and rec.get("kind") in ("run", "delegation"):
                    records.append(rec)
    return records


def _specs(settings: Any) -> dict[str, dict[str, Any]]:
    """Provider name -> {kind, ...values} for every provider that declares pricing."""
    out: dict[str, dict[str, Any]] = {}
    for name, cfg in settings.providers.items():
        kind = cfg.pricing.kind
        if kind and kind != "none":
            out[name] = {"kind": kind, **cfg.pricing.values}
    return out


def _aliases(settings: Any) -> dict[str, str]:
    """Record tag -> provider name: every declared name, plus each provider's
    vendor when only one provider claims it. A run record tagged `zai` groups
    under the provider named `glm`."""
    names = {name: name for name in settings.providers}
    by_vendor: dict[str, list[str]] = defaultdict(list)
    for name, cfg in settings.providers.items():
        if cfg.vendor:
            by_vendor[cfg.vendor].append(name)
    for vendor, owners in by_vendor.items():
        if len(owners) == 1:
            names.setdefault(vendor, owners[0])
    return names


def _build_pricing(settings: Any) -> Pricing | None:
    """The cost.py `Pricing` over the config's `[pricing]` table, or None.

    The legacy object reads `provider` keyed by lane; the new config keys
    providers by name, so the provider map is injected from the provider
    pricing specs. `None` means no pricing is configured and every USD column
    stays null.
    """
    data = dict(settings.pricing)
    data["provider"] = _specs(settings)
    counterfactual = data.get("counterfactual")
    try:
        return Pricing(data, counterfactual=counterfactual)
    except SystemExit:
        return None


def _run_row(rec: Mapping[str, Any], pricing: Pricing | None, cf_model: str | None,
             specs: dict[str, dict[str, Any]],
             aliases: Mapping[str, str] | None = None) -> dict[str, Any]:
    usage = rec.get("usage") or {}
    passed = recorded_verdict(rec, rec.get("verification_passed"))
    raw = rec.get("provider") or rec.get("lane") or "?"
    provider = (aliases or {}).get(raw, raw)
    bad_usage = [False]

    bad_tokens = [False]

    def _count(key: str, *, token: bool = True) -> int:
        # absent or None counts 0; a present value that is rejected is unknown
        value = read_part(usage, key)
        if value is None:
            bad_usage[0] = True
            bad_tokens[0] = bad_tokens[0] or token
            return 0
        return int(value)

    input_t = _count("input")
    output_t = _count("output")
    cache_read_t = _count("cache_read")
    cache_write_t = _count("cache_write")
    turns_t = _count("turns", token=False)
    raw_calls = rec.get("tool_calls")
    if raw_calls is not None and (
        isinstance(raw_calls, bool) or not isinstance(raw_calls, (int, float))
    ):
        bad_usage[0] = True
    cost = rec.get("cost")
    cf: float | None = None
    if isinstance(cost, dict):
        if bad_tokens[0]:
            cf = None
        elif pricing is not None and cf_model:
            # None means unpriced (tiered model, aggregate above its threshold); keep it.
            cf = pricing.usd_aggregate(
                cf_model, input_t, output_t, cache_read_t, cache_write_t, 0
            )
        else:
            cf = _num(cost.get("counterfactual_usd"))
    row = {
        "lane": provider,
        "provider": provider,
        "model": rec.get("model"),
        "run_id": rec.get("run_id"),
        "delegation_id": rec.get("delegation_id"),
        "ts": _ts(rec),
        "state": rec.get("state"),
        "finish_reason": rec.get("finish_reason"),
        "turns": turns_t,
        "tool_calls": raw_calls if isinstance(raw_calls, (int, float)) else None,
        "usage_invalid": bad_usage[0],
        "verification_passed": passed,
        "input": input_t,
        "output": output_t,
        "cache_read": cache_read_t,
        "cache_write": cache_write_t,
        "counterfactual": cf,
        "counterfactual_usd": cf,
        "provider_usd": None,
        "parent_usd": 0.0,
        "parent_calls": 0,
        "net_saving_usd": None,
        "net_saving_usd_excl_provider": cf,
        "wall_seconds": _num(rec.get("wall_seconds")),
        "ttft_seconds": _num(rec.get("ttft_seconds")),
        "credits": read_part(usage, "credits"),
        "guard_denials": int((rec.get("guard_verdicts") or {}).get("deny") or 0),
        "api_equivalent_usd": None,
        "cost": cost,
        "kind": (specs.get(provider) or {}).get("kind"),
    }
    if rec.get("native_usage"):
        row.update(native_usage=True, cash_usd=read_amount(rec.get("cash_usd")),
                   credits=read_amount(rec.get("credits")), kind="native")
    return row


def _price_row(row: dict[str, Any], specs: dict[str, dict[str, Any]]) -> None:
    """Finish one run row's pricing.

    The run-end `cost` wins when the loop priced the run. Otherwise the value
    `provider_costs()` spread from the config stands — a flat-plan run's fee
    is only knowable there — with the credits rate as the other config-based
    fallback. The plan's API-equivalent estimate is configured, not measured,
    so it does not depend on the run carrying a `cost` dict.
    """
    spec = specs.get(row["provider"])
    if row.get("native_usage"):
        row["provider_usd"] = row.get("cash_usd")
        spec = None
    cost = row.get("cost")
    if not row.get("native_usage") and isinstance(cost, dict):
        run_end = _num(cost.get("provider_usd"))
        if run_end is not None:
            row["provider_usd"] = run_end
    if spec is not None:
        kind = spec["kind"]
        if kind == "credits" and row["provider_usd"] is None:
            rate = _num(spec.get("usd_per_credit"))
            if rate is not None and row["credits"] is not None:
                row["provider_usd"] = read_amount(row["credits"] * rate)
        elif kind == "flat_plan":
            ae = spec.get("api_equivalent")
            if isinstance(ae, Mapping):
                rin, rout, rread = (_num(ae.get(k)) for k in ("input", "output", "cache_read"))
                if None not in (rin, rout, rread) and not row["usage_invalid"]:
                    row["api_equivalent_usd"] = read_amount(
                        (
                            (row["input"] + row["cache_write"]) * rin
                            + row["output"] * rout
                            + row["cache_read"] * rread
                        )
                        / M
                    )

    cf = row["counterfactual"]
    row["net_saving_usd"] = signed_difference(cf, row["provider_usd"])


def _rounds_per_delegation(provider: str, delegations: list[dict[str, Any]],
                           aliases: Mapping[str, str] | None = None) -> float | None:
    """Average rounds per delegation for one provider, over delegations it touched."""
    known = aliases or {}
    total, count = 0, 0
    for d in delegations:
        rounds = [
            r for r in (d.get("rounds") or [])
            if isinstance(r, dict)
            and known.get(r.get("provider"), r.get("provider")) == provider
        ]
        if rounds:
            total += len(rounds)
            count += 1
    return (total / count) if count else None


def _provider_rows(run_rows: list[dict[str, Any]],
                   delegations: list[dict[str, Any]],
                   vendors: Mapping[str, str | None],
                   aliases: Mapping[str, str] | None = None) -> list[dict[str, Any]]:
    groups: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for r in run_rows:
        groups[r["provider"]].append(r)
    out: list[dict[str, Any]] = []
    for provider in sorted(groups):
        g = groups[provider]
        n = len(g)
        passed = sum(1 for r in g if r["verification_passed"] is True)
        cf = _sum_or_none([r["counterfactual"] for r in g])
        prov = _sum_or_none([r["provider_usd"] for r in g])
        api = _sum_or_none([r["api_equivalent_usd"] for r in g])
        out.append({
            "provider": provider,
            "vendor": vendors.get(provider),
            "runs": n,
            "verified_passed": passed,
            "verified_rate": passed / n if n else None,
            "tokens_in": _count_sum(g, "input"),
            "tokens_out": _count_sum(g, "output"),
            "tokens_cache_read": _count_sum(g, "cache_read"),
            "tokens_cache_write": _count_sum(g, "cache_write"),
            "credits": _sum_or_none([r["credits"] for r in g]),
            "provider_usd": prov,
            "api_equivalent_usd": api,
            "counterfactual_usd": cf,
            "saving_usd": signed_difference(cf, prov),
            "wall_p50": _percentile([r["wall_seconds"] for r in g], 0.5),
            "wall_p90": _percentile([r["wall_seconds"] for r in g], 0.9),
            "ttft_p50": _percentile([r["ttft_seconds"] for r in g], 0.5),
            "rounds_per_delegation": _rounds_per_delegation(provider, delegations, aliases),
            "guard_denials": sum(r["guard_denials"] for r in g),
        })
    return out


def _round_tests(value: Any) -> int:
    """A round's test count: the int itself, or a dict's ``counts.total``; else 0."""
    if isinstance(value, int) and not isinstance(value, bool):
        return value
    if isinstance(value, Mapping):
        counts = value.get("counts")
        if isinstance(counts, Mapping):
            total = counts.get("total")
            if isinstance(total, int) and not isinstance(total, bool):
                return total
    return 0


def _delegation_row(d: Mapping[str, Any], provider_usd: float | None,
                    aliases: Mapping[str, str] | None = None) -> dict[str, Any]:
    rounds = [r for r in (d.get("rounds") or []) if isinstance(r, dict)]
    reviews = [r for r in (d.get("reviews") or []) if isinstance(r, dict)]
    known = aliases or {}
    providers = sorted({
        known.get(r.get("provider"), r.get("provider")) for r in rounds if r.get("provider")
    })
    usage_total = d.get("usage_total") or {}
    if usage_total.get("invalid") is True:
        tokens = None  # the loop saw a rejected part: the total is unknown
    elif usage_total.get("total") is not None:
        tokens = _num(usage_total["total"])
    else:
        tokens = _sum_or_none(
            [read_part(usage_total, k) for k in ("input", "output", "cache_read", "cache_write")]
        )
    if tokens is not None:
        tokens = math.trunc(tokens)
    cost_total = d.get("cost_total") or {}
    row = {
        "delegation_id": d.get("delegation_id"),
        "bench_run_id": d.get("bench_run_id"),
        "orchestrator": d.get("orchestrator"),
        "providers": providers,
        "status": d.get("status"),
        "rounds": len(rounds),
        "reviews": len(reviews),
        "tests": sum(_round_tests(r.get("tests")) for r in rounds),
        "tokens": tokens,
        "provider_usd": provider_usd,
        "counterfactual_usd": _num(cost_total.get("counterfactual_usd")),
        "wall_seconds": _num(d.get("wall_seconds")),
        "verified_pass": d.get("verified_pass"),
        "ts": _ts(d),
    }
    if "uat" in d:
        row["uat"] = d["uat"]
    return row


def _run_entries(value: Any) -> list[dict[str, Any]]:
    """A delegation field as run entries: one dict, or a list of dicts."""
    if isinstance(value, dict):
        return [value]
    if isinstance(value, list):
        return [entry for entry in value if isinstance(entry, dict)]
    return []


def _role_run_ids(delegations: list[Mapping[str, Any]]) -> tuple[set[str], set[str], set[str]]:
    """The run ids each delegation names: builder rounds, reviews, and setup/test_writer."""
    builders: set[str] = set()
    reviews: set[str] = set()
    setups: set[str] = set()
    for d in delegations:
        for entry in _run_entries(d.get("rounds")):
            run_id = entry.get("run_id")
            if isinstance(run_id, str):
                builders.add(run_id)
        for entry in _run_entries(d.get("reviews")):
            run_id = entry.get("run_id")
            if isinstance(run_id, str):
                reviews.add(run_id)
        for key in ("setup", "test_writer"):
            for entry in _run_entries(d.get(key)):
                run_id = entry.get("run_id")
                if isinstance(run_id, str):
                    setups.add(run_id)
    return builders, reviews, setups


_NEVER_WORKED = frozenset({"refused", "auth", "no_lane", "backend_error"})
_BAD_ENTRY_STATUS = frozenset({
    "failed", "no_report", "backend_error", "timeout", "partial", "violated_tests",
    "needs_test_change",
})


def _is_pos_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value > 0


def _is_nonzero_int(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and value != 0


def _entry_round(entry: Mapping[str, Any]) -> Any:
    for key in ("round_index", "round"):
        value = entry.get(key)
        if value is not None and not isinstance(value, (list, dict)):
            return value
    return None


def _builder_entries(delegations: list[Mapping[str, Any]]) -> dict[str, list[dict[str, Any]]]:
    """run_id -> its round entries in trace order, each with the ``tests`` value, the
    entry's own ``status``, whether it carries violations (its own, or round-wide in a
    parallel round), whether it is a parallel worker entry and has a worker-written
    status (``status_source == "worker"``), and whether it is the final entry of a
    delegation whose ``verified_pass`` is exactly True (``lifted``)."""
    out: dict[str, list[dict[str, Any]]] = {}
    for d in delegations:
        lift = d.get("verified_pass") is True
        entries = _run_entries(d.get("rounds"))
        final_id = None
        for entry in entries:
            if isinstance(entry.get("run_id"), str):
                final_id = id(entry)
        is_mode_parallel = d.get("mode") == "parallel"
        groups: dict[Any, list[dict[str, Any]]] = {}
        for entry in entries:
            key = _entry_round(entry)
            groups.setdefault(key if is_mode_parallel is False else None, []).append(entry)
        if is_mode_parallel:
            groups = {None: entries}
        parallel_ids: set[int] = set()
        wide_ids: set[int] = set()
        for key, group in groups.items():
            distinct = len({e.get("run_id") for e in group})
            shared = key is not None and distinct > 1
            if is_mode_parallel or shared:
                parallel_ids.update(id(e) for e in group)
                if any(e.get("status") == "violated_tests" or bool(e.get("violations"))
                       for e in group):
                    wide_ids.update(id(e) for e in group)
        for entry in entries:
            run_id = entry.get("run_id")
            if not isinstance(run_id, str):
                continue
            parallel = id(entry) in parallel_ids
            out.setdefault(run_id, []).append({
                "tests": entry.get("tests"),
                "status": entry.get("status"),
                "violated": entry.get("status") == "violated_tests"
                or bool(entry.get("violations")) or id(entry) in wide_ids,
                "parallel": parallel,
                "judgeable": not parallel or entry.get("status_source") == "worker",
                "lifted": lift and id(entry) == final_id,
            })
    return out


def _round_passed(tests: Any, run_passed: bool) -> bool:
    """Whether a builder run passed: its round's own tests first, else the run flag.

    A bool ``tests.passed`` decides. Otherwise, when ``passed`` is absent/null,
    a usable ``counts`` dict decides: an int total above zero with int
    ``failed == 0`` passes and ``failed > 0`` fails. Anything else (including
    an int ``tests``) falls back to the run record's ``verification_passed``
    being exactly ``True``.
    """
    if isinstance(tests, Mapping):
        passed = tests.get("passed", _ABSENT)
        if isinstance(passed, bool):
            return passed
        if passed is None or passed is _ABSENT:
            counts = tests.get("counts")
            if isinstance(counts, Mapping):
                total = counts.get("total")
                failed = counts.get("failed")
                if (
                    isinstance(total, int) and not isinstance(total, bool) and total > 0
                    and isinstance(failed, int) and not isinstance(failed, bool)
                ):
                    if failed == 0:
                        return True
                    if failed > 0:
                        return False
    return run_passed


def _entry_result(item: Mapping[str, Any], run_flag: Any) -> str:
    """One round entry as "pass", "fail", "violation" or "none" (no result)."""
    if item["violated"]:
        return "violation"
    status = item["status"]
    if not item["judgeable"]:
        return "fail"
    if item["parallel"]:
        if status != "done":
            return "fail"
    elif status is not None and status != "done":
        return "fail"
    tests = item["tests"]
    if (
        isinstance(tests, Mapping)
        and "cmd" in tests
        and isinstance(tests["cmd"], str)
        and is_noop_verification(tests["cmd"])
    ):
        return "pass" if item["lifted"] else "none"
    no_result = _round_passed(tests, False) != _round_passed(tests, True)
    if not no_result:
        return "pass" if _round_passed(tests, False) else "fail"
    if item["lifted"]:
        return "pass"
    if run_flag is True:
        return "pass"
    if run_flag is False:
        return "fail"
    return "none"


def _run_roles(run_rows: list[dict[str, Any]],
               delegations: list[Mapping[str, Any]]) -> dict[str, Any]:
    """Classify runs by role from the delegation trace, never from names.

    Precedence is rounds (builder), reviews (review), setup plus test_writer
    (setup), then unclassified. Only runs with a run record are counted.
    """
    builders, reviews, setups = _role_run_ids(delegations)
    entries = _builder_entries(delegations)
    builder: dict[str, Any] = {
        "runs": 0, "verified_passed": 0, "pass_rate": None, "by_provider": {},
        "never_worked": 0, "unresolved": 0, "pass_rate_resolved": None,
        "passed_after_retry": 0, "unjudgeable_pre_s132": 0,
    }
    review = {"runs": 0, "verified_passed": 0}
    setup = {"runs": 0}
    unclassified = {"runs": 0}
    for row in run_rows:
        run_id = row.get("run_id")
        passed = row.get("verification_passed") is True
        provider = row.get("provider") or "?"
        if run_id in builders:
            items = entries.get(run_id, [])
            turns = row.get("turns", 1)
            worked = (_is_nonzero_int(row.get("tool_calls"))
                      or _is_nonzero_int(row.get("output")) or _is_nonzero_int(turns))
            invalid = bool(row.get("usage_invalid"))
            finish = row.get("finish_reason")
            if not worked and not invalid and (
                (isinstance(finish, str) and finish in _NEVER_WORKED)
                or any(i["status"] == "backend_error" for i in items)
            ):
                builder["never_worked"] += 1
                nw = builder["by_provider"].setdefault(
                    provider, {"runs": 0, "verified_passed": 0}
                )
                nw["never_worked"] = nw.get("never_worked", 0) + 1
                continue
            builder["runs"] += 1
            by_provider = builder["by_provider"].setdefault(
                provider, {"runs": 0, "verified_passed": 0}
            )
            by_provider["runs"] += 1
            if any(not i["judgeable"] for i in items):
                builder["unjudgeable_pre_s132"] = builder.get("unjudgeable_pre_s132", 0) + 1
                by_provider["unjudgeable_pre_s132"] = (
                    by_provider.get("unjudgeable_pre_s132", 0) + 1
                )
            if invalid:
                builder["unresolved"] += 1
                continue
            flag = row.get("verification_passed")
            results = [_entry_result(i, flag if isinstance(flag, bool) else None)
                       for i in items] or ["none"]
            if finish is not None and not isinstance(finish, str):
                results.append("fail")
            if "fail" in results or "violation" in results:
                if ("violation" not in results and results[-1] == "pass"
                        and "fail" in results):
                    builder["passed_after_retry"] += 1
                    by_provider["passed_after_retry"] = (
                        by_provider.get("passed_after_retry", 0) + 1
                    )
            elif "none" in results:
                builder["unresolved"] += 1
            else:
                builder["verified_passed"] += 1
                by_provider["verified_passed"] += 1
        elif run_id in reviews:
            review["runs"] += 1
            if passed:
                review["verified_passed"] += 1
        elif run_id in setups:
            setup["runs"] += 1
        else:
            unclassified["runs"] += 1
    if builder["runs"]:
        builder["pass_rate"] = round(builder["verified_passed"] / builder["runs"], 3)
    resolved = builder["runs"] - builder["unresolved"]
    if resolved > 0:
        builder["pass_rate_resolved"] = round(builder["verified_passed"] / resolved, 3)
    return {
        "builder": builder,
        "review": review,
        "setup": setup,
        "unclassified": unclassified,
    }


def _builder_line(run_roles: Mapping[str, Any]) -> str:
    """The text summary line: builder runs, verified passes and the pass rate."""
    builder = run_roles.get("builder") or {}
    runs = builder.get("runs") or 0
    passed = builder.get("verified_passed") or 0
    rate = builder.get("pass_rate")
    pct = "n/a" if rate is None else f"{rate * 100:.1f}%"
    line = f"builder runs: {passed} of {runs} verified ({pct})"
    unjudgeable = builder.get("unjudgeable_pre_s132") or 0
    if unjudgeable:
        line += f", {unjudgeable} unjudgeable (pre-S132 parallel)"
    return line


def _recorded_run_usd(delegations: list[Mapping[str, Any]],
                      aliases: Mapping[str, str]) -> dict[tuple[str, str], float]:
    """(delegation_id, provider) -> one run's share of the recorded cost total.

    The delegation record's `cost_total.provider_usd` split evenly over the
    runs of that provider it names: the fallback when no config prices the
    provider and the run's own cost is null.
    """
    out: dict[tuple[str, str], float] = {}
    for d in delegations:
        cost_total = d.get("cost_total")
        total = _num(cost_total.get("provider_usd")) if isinstance(cost_total, dict) else None
        if total is None or d.get("delegation_id") is None:
            continue
        counts: dict[str, int] = {}
        for r in (d.get("rounds") or []):
            if isinstance(r, dict) and r.get("provider"):
                name = aliases.get(r["provider"], r["provider"])
                counts[name] = counts.get(name, 0) + 1
        for name, n in counts.items():
            out[(d["delegation_id"], name)] = total / n
    return out


def price_delegations(delegation_records: list[Mapping[str, Any]],
                      run_rows: list[dict[str, Any]]) -> dict[str, float | None]:
    """delegation_id -> the worker cost the report shows for it, or None.

    The record's own `cost_total.provider_usd` when the loop could price it;
    otherwise the (spread) run costs of every run its rounds, reviews and
    setup runs name. USD never treats a null as zero, so one unknown run
    leaves the delegation unknown.
    """
    by_run = {r["run_id"]: r["provider_usd"] for r in run_rows if r.get("run_id")}
    out: dict[str, float | None] = {}
    for d in delegation_records:
        did = d.get("delegation_id")
        cost_total = d.get("cost_total")
        recorded = _num(cost_total.get("provider_usd")) if isinstance(cost_total, dict) else None
        if recorded is not None:
            out[did] = recorded
            continue
        costs = [
            by_run[entry["run_id"]]
            for key in ("rounds", "reviews", "setup")
            for entry in (d.get(key) or [])
            if isinstance(entry, dict) and entry.get("run_id") in by_run
        ]
        out[did] = _sum_or_none(costs) if costs else None
    return out


def _priced_run_rows(settings: Any, records: list[dict[str, Any]]):
    """(run_rows, delegation_records, aliases, counterfactual), fully priced.

    Every allocation, in order: the run-end `cost`, the config's spread
    (a flat-plan month's fee over that month's runs, taken from the config's
    `PricingSpec` even when the legacy `[pricing]` table cannot build a
    `Pricing`), then the recorded delegation total shared over its runs.
    """
    pricing = _build_pricing(settings)
    specs = _specs(settings)
    aliases = _aliases(settings)
    cf_model = pricing.resolve(pricing.counterfactual) if pricing is not None else None
    run_rows = [_run_row(r, pricing, cf_model, specs, aliases)
                for r in records if r.get("kind") == "run"]
    provider_costs(pricing, run_rows, specs)
    for row in run_rows:
        _price_row(row, specs)
    delegation_records = sorted(
        (r for r in records if r.get("kind") == "delegation"),
        key=lambda r: _ts(r) or 0.0,  # unusable ts sorts first, never compared as None
    )
    recorded = _recorded_run_usd(delegation_records, aliases)
    for row in run_rows:
        if row["provider_usd"] is None and not row.get("native_usage"):
            share = recorded.get((row.get("delegation_id"), row["provider"]))
            if share is not None:
                row["provider_usd"] = share
    return run_rows, delegation_records, aliases, cf_model


def worker_usd(config_path: Path, records: list[dict[str, Any]]) -> float | None:
    """What a bench cell's worker runs cost, or None when that is unknown.

    The one delegation cost the bench CSV shows: the cell's delegation records'
    totals when the loop priced them, else the config's spread over the cell's
    runs (`config_path` is the cell config `bench/run.py` wrote). Unknown
    costs stay unknown — null is never zero.
    """
    try:
        settings = config_load(extra=config_path)
    except ConfigError:
        return None
    run_rows, delegation_records, _aliases, _cf = _priced_run_rows(settings, records)
    if not delegation_records:
        return None
    costs = price_delegations(delegation_records, run_rows)
    return _sum_or_none([costs.get(d.get("delegation_id")) for d in delegation_records])


def build(traces: list[Path], since: dt.datetime | None, bench_run: str | None) -> Report:
    """Build the report from schema-3 trace files, filtered by `since`/`bench_run`."""
    settings = config_load()
    records = read_records(traces)
    if since is not None:
        cutoff = since.timestamp()
        records = [r for r in records if (_t := _ts(r)) is not None and _t >= cutoff]
    if bench_run is not None:
        records = [r for r in records if r.get("bench_run_id") == bench_run]

    run_rows, delegation_records, aliases, cf_model = _priced_run_rows(settings, records)
    costs = price_delegations(delegation_records, run_rows)
    vendors = {name: cfg.vendor for name, cfg in settings.providers.items()}
    used = {row["provider"] for row in run_rows}
    plan_price_notes = [
        f"{name}: plan usage, cash price unknown"
        for name, spec in sorted(_specs(settings).items())
        if name in used and spec.get("kind") == "flat_plan"
        and _num(spec.get("monthly_usd")) is None
    ]
    return Report(
        providers=_provider_rows(run_rows, delegation_records, vendors, aliases),
        delegations=[
            _delegation_row(d, costs.get(d.get("delegation_id")), aliases)
            for d in delegation_records
        ],
        lanes=lane_rows(run_rows),
        runs=len(run_rows),
        counterfactual=cf_model,
        plan_price_notes=plan_price_notes,
        run_roles=_run_roles(run_rows, delegation_records),
    )


def _report_data(report: Report) -> dict[str, Any]:
    return {
        "meta": {
            "generated": dt.datetime.now(dt.UTC).isoformat(),
            "runs": report.runs,
            "delegations": len(report.delegations),
            "counterfactual": report.counterfactual,
        },
        "providers": report.providers,
        "delegations": report.delegations,
        "run_roles": report.run_roles,
    }


def render_html(report: Report) -> str:
    """The self-contained dashboard: the template with the JSON data embedded."""
    data = json.dumps(_report_data(report), ensure_ascii=False).translate(
        str.maketrans({"<": r"\u003c", ">": r"\u003e", "&": r"\u0026"})
    )
    return TEMPLATE.read_text(encoding="utf-8").replace("__DATA__", data)


def _fmt(v: Any, kind: str) -> str:
    if v is None:
        return "null"
    if kind == "usd":
        return f"{v:,.2f}"
    if kind == "int":
        return f"{int(v):,}"
    if kind == "pct":
        return f"{v * 100:.0f}%"
    if kind == "wall":
        return f"{v:,.1f}"
    return str(v)


def _print_delegations(rows: list[dict[str, Any]], out: Any = sys.stdout) -> None:
    cols = [
        ("delegation_id", "delegation", "str"),
        ("bench_run_id", "bench", "str"),
        ("providers", "provider", "str"),
        ("status", "status", "str"),
        ("rounds", "rounds", "int"),
        ("reviews", "reviews", "int"),
        ("tests", "tests", "int"),
        ("tokens", "tokens", "int"),
        ("provider_usd", "usd", "usd"),
        ("wall_seconds", "wall_s", "wall"),
    ]
    body: list[list[str]] = []
    for r in rows:
        body.append([
            _fmt(r.get("delegation_id"), "str"),
            _fmt(r.get("bench_run_id"), "str"),
            ",".join(r.get("providers") or []),
            _fmt(r.get("status"), "str"),
            _fmt(r.get("rounds"), "int"),
            _fmt(r.get("reviews"), "int"),
            _fmt(r.get("tests"), "int"),
            _fmt(r.get("tokens"), "int"),
            _fmt(r.get("provider_usd"), "usd"),
            _fmt(r.get("wall_seconds"), "wall"),
        ])
    widths = [
        max(len(h), *(len(b[i]) for b in body)) if body else len(h)
        for i, (_k, h, _kind) in enumerate(cols)
    ]
    print("  ".join(h.ljust(w) if i == 0 else h.rjust(w)
                    for i, ((_k, h, _), w) in enumerate(zip(cols, widths, strict=True))), file=out)
    print("-" * (sum(widths) + 2 * (len(widths) - 1)), file=out)
    for b in body:
        print("  ".join(v.ljust(w) if i == 0 else v.rjust(w)
                        for i, (v, w) in enumerate(zip(b, widths, strict=True))), file=out)


def _csv_cell(v: Any) -> Any:
    if v is None:
        return ""
    if isinstance(v, (dict, list)):
        return json.dumps(v)
    return v


def _write_csv(report: Report, out_dir: Path) -> None:
    out_dir.mkdir(parents=True, exist_ok=True)
    for name, fields, rows in (
        ("providers.csv", PROVIDER_FIELDS, report.providers),
        ("delegations.csv", DELEGATION_FIELDS, report.delegations),
    ):
        with open(out_dir / name, "w", newline="", encoding="utf-8") as fh:
            writer = csv.DictWriter(fh, fieldnames=fields, extrasaction="ignore")
            writer.writeheader()
            for row in rows:
                writer.writerow({k: _csv_cell(row.get(k)) for k in fields})


def _parse_since(text: str | None) -> dt.datetime | None:
    if not text:
        return None
    return dt.datetime.fromisoformat(text.replace("Z", "+00:00"))


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        prog="subagent report", description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    ap.add_argument("--trace", nargs="+", type=Path, default=DEFAULT_TRACES,
                    help="trace files to read (default: the usual session traces)")
    ap.add_argument("--since", metavar="ISO", default=None,
                    help="only records at or after this ISO timestamp")
    ap.add_argument("--bench-run", dest="bench_run", metavar="ID", default=None,
                    help="only records from this bench run")
    ap.add_argument("--json", action="store_true", help="print JSON instead of tables")
    ap.add_argument("--csv", metavar="DIR", type=Path, default=None,
                    help="write providers.csv and delegations.csv into DIR")
    ap.add_argument("--html", metavar="FILE", type=Path, default=None,
                    help="write the self-contained dashboard to FILE")
    raw = list(sys.argv[1:] if argv is None else argv)
    if raw and raw[0] == "report":
        raw = raw[1:]
    args = ap.parse_args(raw)

    try:
        report = build(args.trace, _parse_since(args.since), args.bench_run)
    except ConfigError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1

    if args.csv:
        _write_csv(report, args.csv)
        print(f"wrote {args.csv}/providers.csv, delegations.csv")

    if args.json:
        print(json.dumps(_report_data(report), indent=2))
        return 0

    print(f"counterfactual model: {report.counterfactual or 'unknown'}")
    print(f"runs: {report.runs}  delegations: {len(report.delegations)}")
    print_table(report.lanes, out=sys.stdout)
    for note in report.plan_price_notes:
        print(note)
    print()
    print(_builder_line(report.run_roles))
    print()
    _print_delegations(report.delegations, sys.stdout)

    if args.html:
        args.html.parent.mkdir(parents=True, exist_ok=True)
        args.html.write_text(render_html(report), encoding="utf-8")
        print(f"wrote {args.html}")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
