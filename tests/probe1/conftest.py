"""PROBE-1 fixtures: lanes, lane plans, a recording prompt turn and trace helpers.

Everything is offline: prompt turns are fakes, health answers are patched, the trace and
lane status live under tmp_path. See wiki/status/probe1/CONTRACT.md.
"""

from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any

import pytest

from subagent.lane_status import LaneStatusStore
from tests import test_trace_schema
from tests.conftest import default_providers
from tests.e1._helpers import build_settings, run_line, write_plan

# The probe record's shape is pinned here as well as in CONTRACT.md, so the autouse schema
# check validates every record this suite makes even before test_trace_schema.py lists it.
PROBE_REQUIRED = {"lane", "mode", "outcome", "tokens", "cost", "reason", "elapsed_seconds"}
test_trace_schema.REQUIRED.setdefault("probe", set(PROBE_REQUIRED))

TABLE = """## Usage envelopes

| Lane | Measured so far | Envelope | Reserve (never planned) |
|---|---|---|---|
| glm | - | {glm} | - |
| omlx (local) | - | {omlx} | - |
"""


def remote(**over: Any) -> dict[str, Any]:
    table = {
        "driver": "claude", "base_url": "https://api.example.test/anthropic", "model": "m-test",
        "api_key_env": "GLM_API_KEY", "vendor": "zai",
    }
    table.update(over)
    return table


def plan_file(tmp_path: Path, *, glm: str = "at most 2 runs a day",
              omlx: str = "at most 1 runs a day") -> Path:
    return write_plan(tmp_path, TABLE.format(glm=glm, omlx=omlx))


def lane_settings(tmp_path: Path, lanes=("glm",), *, plan: Path | None = None):
    tables = {name: remote() for name in lanes}
    return build_settings(tmp_path, provider_tables=tables, plan=plan)


def omlx_settings(tmp_path: Path, monkeypatch, *, plan: Path | None = None):
    monkeypatch.setenv("OMLX_API_KEY", "local-key")
    return build_settings(tmp_path, provider_tables={"omlx": default_providers()["omlx"]},
                          plan=plan)


class Prompter:
    """A fake prompt turn that records each call and returns a scripted outcome."""

    def __init__(self, outcome: dict[str, Any] | Exception | None = None) -> None:
        self.calls: list[str] = []
        self.outcome = outcome if outcome is not None else {
            "ok": True, "state": "completed", "error": None, "input_tokens": 12,
            "output_tokens": 3, "cost": {"provider_usd": 0.0021},
        }

    def __call__(self, settings: Any, cfg: Any) -> dict[str, Any]:
        self.calls.append(cfg.name)
        if isinstance(self.outcome, Exception):
            raise self.outcome
        return dict(self.outcome)


def store_for(settings) -> LaneStatusStore:
    return LaneStatusStore(settings.session_root)


def trace_file(settings) -> Path:
    return Path(settings.trace)


def records(settings, kind: str | None = None) -> list[dict[str, Any]]:
    path = trace_file(settings)
    if not path.exists():
        return []
    rows = [json.loads(line) for line in path.read_text().splitlines() if line.strip()]
    return [r for r in rows if kind is None or r.get("kind") == kind]


def seed_runs(settings, lane: str, count: int) -> None:
    now = time.time()
    path = trace_file(settings)
    with path.open("a") as handle:
        for n in range(count):
            handle.write(run_line(now - 60 - n, lane, n=n) + "\n")


def runs_today(settings, lane: str) -> int:
    snap = store_for(settings).snapshot(settings, count_runs=True)
    return int((snap[lane].get("runs") or {}).get("day", 0))


@pytest.fixture
def no_real_prompt(monkeypatch):
    """A real prompt turn must never start in these tests."""
    def boom(*a, **k):
        raise AssertionError("a real prompt turn was started")

    monkeypatch.setattr("subagent.cli._prompt_turn", boom)
