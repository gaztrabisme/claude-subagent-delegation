"""G1m item 4: T5 never merges a malformed mechanism; it shows a failed entry and a warning."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from tests.g5._helpers import commit, git, make_repo, run_json

S = "harm3_coverage.py"
HDR = "| Rank | Rule (source) | Breaks | Evidence | Harm | Score | Cheapest mechanism |\n|---|---|---|---|---|---|---|\n"


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    r = make_repo(tmp_path)
    commit(r, "init", files={"a.py": "1"})
    return r


def go(repo: Path, tmp_path: Path, mechs: list[Any]) -> dict:
    aud = tmp_path / "audit.md"
    aud.write_text("# A\n\n" + HDR + "| 2 | Rule | b | e | 3 | 9 | m |\n", encoding="utf-8")
    mp = tmp_path / "map.json"
    mp.write_text(json.dumps({"2": mechs}), encoding="utf-8")
    return run_json(S, ["--repo", repo, "--audit", aud, "--map", mp, "--base", "fuse"])


def good(repo: Path, **over: Any) -> dict:
    m: dict[str, Any] = {
        "mechanism": "m", "covers": "full", "paths": ["a.py"],
        "merge": git(repo, "rev-parse", "HEAD").strip(),
    }
    for k, v in over.items():
        if v is ...:
            del m[k]
        else:
            m[k] = v
    return m


CASES = [
    ("paths", {"paths": ...}),
    ("paths", {"paths": "a.py"}),
    ("paths", {"paths": {"a.py": 1}}),
    ("paths", {"paths": None}),
    ("paths", {"paths": []}),
    ("covers", {"covers": ...}),
    ("covers", {"covers": "complete"}),
    ("covers", {"covers": "FULL"}),
    ("covers", {"covers": None}),
    ("merge", {"merge": ...}),
]


@pytest.mark.parametrize(("field", "over"), CASES, ids=[f"{f}-{list(o.values())[0]!r}" for f, o in CASES])
def test_malformed_mechanism_is_not_merged(repo: Path, tmp_path: Path, field: str, over: dict) -> None:
    out = go(repo, tmp_path, [good(repo, **over)])
    row = out["rows"][0]
    mech = row["mechanisms"][0]
    assert mech["merged"] is False
    assert mech["failed"] and any(field in f for f in mech["failed"]), mech["failed"]
    assert row["status"] == "none"
    assert (out["covered"], out["part"], out["none"]) == (0, 0, 1)
    assert out["warnings"], "a malformed mechanism must raise a warning"
    assert any(field in w or "2" in w for w in out["warnings"])


def test_malformed_does_not_block_a_good_sibling(repo: Path, tmp_path: Path) -> None:
    out = go(repo, tmp_path, [good(repo, paths=[]), good(repo, covers="part")])
    row = out["rows"][0]
    assert [m["merged"] for m in row["mechanisms"]] == [False, True]
    assert row["status"] == "part"
    assert out["warnings"]


def test_malformed_full_cannot_cover(repo: Path, tmp_path: Path) -> None:
    out = go(repo, tmp_path, [good(repo, paths="a.py")])
    assert out["covered"] == 0 and out["rows"][0]["status"] == "none"


def test_wellformed_mechanism_has_no_warning(repo: Path, tmp_path: Path) -> None:  # guard
    out = go(repo, tmp_path, [good(repo)])
    assert out["rows"][0]["status"] == "covered"
    assert out["warnings"] == []
    assert out["rows"][0]["mechanisms"][0]["failed"] == []
