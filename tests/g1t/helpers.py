"""Shared builders for the G1t tests: configs, trace records, the bench module."""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
TS = 1789700600.0
NAN = float("nan")
INF = float("inf")

# value, id. Each is rejected by read_amount.
BAD_AMOUNTS: list[tuple[Any, str]] = [
    (NAN, "nan"), (INF, "inf"), (-INF, "neg-inf"), (-1, "neg1"), (True, "true"),
    ("abc", "garbage"), ("nan", "nan-string"), (10**400, "huge-int"),
]
BAD_IDS = [i for _, i in BAD_AMOUNTS]
BAD_VALUES = [v for v, _ in BAD_AMOUNTS]


def load_bench_run():
    name = "g1t_bench_run"
    if name in sys.modules:
        return sys.modules[name]
    spec = importlib.util.spec_from_file_location(name, ROOT / "bench" / "run.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


def isolate_config(monkeypatch, tmp_path: Path) -> None:
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg"))
    monkeypatch.delenv("SUBAGENT_CONFIG", raising=False)
    monkeypatch.delenv("G1T_UNSET_KEY_VAR", raising=False)


def provider_block(name: str, pricing: str = "", extra: str = "") -> str:
    return (
        f'[providers.{name}]\ndriver = "claude"\nmodel = "{name}-test"\n'
        f'api_key_env = "G1T_UNSET_KEY_VAR"\n{extra}\n'
        + (f"[providers.{name}.pricing]\n{pricing}\n" if pricing else "")
    )


def write_config(tmp_path: Path, text: str, name: str = "config.toml") -> Path:
    path = tmp_path / name
    path.write_text(text, encoding="utf-8")
    return path


def write_trace(tmp_path: Path, records: list[dict], name: str = "trace.jsonl") -> Path:
    path = tmp_path / name
    path.write_text("\n".join(json.dumps(r) for r in records) + "\n", encoding="utf-8")
    return path


def run_rec(run_id: str, provider: str, *, did: str | None = None, usage: dict | None = None,
            cost: Any = None, **extra: Any) -> dict:
    rec = {
        "kind": "run", "run_id": run_id, "delegation_id": did, "provider": provider,
        "lane": provider, "ts": TS, "usage": usage if usage is not None else {},
        "cost": cost,
    }
    rec.update(extra)
    return rec


def deleg_rec(did: str, rounds: list[tuple[str, str]], *, usage_total: Any = None,
              cost_total: Any = None, **extra: Any) -> dict:
    rec = {
        "kind": "delegation", "delegation_id": did, "ts": TS,
        "rounds": [{"provider": p, "run_id": r} for p, r in rounds],
        "reviews": [],
        "cost_total": cost_total if cost_total is not None
        else {"provider_usd": None, "counterfactual_usd": None},
    }
    if usage_total is not None:
        rec["usage_total"] = usage_total
    rec.update(extra)
    return rec
