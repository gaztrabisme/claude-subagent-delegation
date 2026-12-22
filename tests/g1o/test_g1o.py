"""G1o: m7 with ragged hold rows, non-numeric trip-wire window share (offline)."""

from __future__ import annotations

from pathlib import Path

import pytest

if not (Path(__file__).resolve().parents[2] / "scripts/owner_dashboard.py").is_file():
    pytest.skip("Private owner dashboard omitted from the public export", allow_module_level=True)

from tests.g1f._helpers import overhead, row, scorecard, write_json
from tests.owner_dash_g7._helpers import by_id, load, ok_run, regs, warnings

MSG = "no reading: trip-wire evaluated on a null window share"
GOOD = "| H1 | a | b | c | e | s | d | 2026-11-01 |\n"


# ---- item 1: m7 ragged rows ---------------------------------------------------------------


@pytest.mark.parametrize(
    ("ragged", "named"),
    [
        ("| HRAG | a | b | c |\n", "HRAG"),
        ("| HRAG | a | b | c | e | s | d | 2026-12-01 | extra |\n", "HRAG"),
        ("| | a | b | c |\n", "(blank)"),
        ("| | a | b | c | e | s | d | 2026-12-01 | extra |\n", "(blank)"),
    ],
)
def test_ragged_hold_row_makes_m7_no_reading(tmp_path: Path, ragged: str, named: str) -> None:
    out = tmp_path / "o"
    ok_run(out, registers=regs(tmp_path / "r.md", GOOD + ragged))
    data = load(out, "scorecard")
    m7 = by_id(data)["m7"]
    assert m7["value"] is None
    assert m7["display"] == "no reading yet" and m7["status"] == "no reading yet"
    assert any(named in w for w in warnings(data)), warnings(data)


def test_well_formed_holds_keep_m7_count(tmp_path: Path) -> None:  # guard
    rows = GOOD + "| H2 | a | b | c | e | s | d | 2026-12-30 |\n"
    out = tmp_path / "o"
    ok_run(out, registers=regs(tmp_path / "r.md", rows))
    m7 = by_id(load(out, "scorecard"))["m7"]
    assert m7["value"] == 2 and m7["status"] == "reading"


# ---- item 2: non-numeric window share -----------------------------------------------------


def _trip(tmp_path: Path, **changes):
    ov = overhead(**changes)
    data, warns = scorecard(tmp_path / "o", ["--overhead", str(write_json(tmp_path / "ov.json", ov))])
    return row(data, "t12trip"), warns


BAD = ["71.4", "", True, False, [71.4], [], {"v": 1}, {}]


@pytest.mark.parametrize("tripped", [False, True])
@pytest.mark.parametrize("which", ["current", "previous"])
@pytest.mark.parametrize("bad", BAD, ids=repr)
def test_non_numeric_share_gives_no_reading(tmp_path: Path, tripped: bool, which: str, bad) -> None:
    r, warns = _trip(tmp_path, **{"tripwire__tripped": tripped, f"tripwire__{which}": bad})
    assert r["value"] is None
    assert r["display"] == MSG
    assert r["note"] == MSG
    assert sum(MSG in w for w in warns) == 1


@pytest.mark.parametrize("tripped", [False, True])
@pytest.mark.parametrize(("cur", "prev"), [(71, 66), (71.4, 66.0), (0, 0), (0.0, 12)])
def test_numeric_shares_keep_reading(tmp_path: Path, tripped: bool, cur, prev) -> None:  # guard
    r, warns = _trip(tmp_path, tripwire__tripped=tripped, tripwire__current=cur, tripwire__previous=prev)
    assert r["value"] is tripped
    assert not any(MSG in w for w in warns)
