"""G1n: trip-wire null-share guard, --now edge cases, ragged hold rows (offline)."""

from __future__ import annotations

from pathlib import Path

import pytest

if not (Path(__file__).resolve().parents[2] / "scripts/owner_dashboard.py").is_file():
    pytest.skip("Private owner dashboard omitted from the public export", allow_module_level=True)

from tests.g1f._helpers import overhead, row, scorecard, write_json
from tests.owner_dash_g7._helpers import by_id, load, ok_run, regs, run, warnings

MSG = "no reading: trip-wire evaluated on a null window share"


def _trip(tmp_path: Path, **changes):
    ov = overhead(**changes)
    data, warns = scorecard(tmp_path / "o", ["--overhead", str(write_json(tmp_path / "ov.json", ov))])
    return row(data, "t12trip"), warns


# ---- item 1 -------------------------------------------------------------------------------


@pytest.mark.parametrize("tripped", [False, True])
@pytest.mark.parametrize("which", ["current", "previous"])
def test_null_share_gives_no_reading_whatever_the_bool(tmp_path: Path, tripped: bool, which: str) -> None:
    r, warns = _trip(tmp_path, **{"tripwire__tripped": tripped, f"tripwire__{which}": None})
    assert r["value"] is None
    assert r["display"] == MSG
    assert r["note"] == MSG
    assert sum(MSG in w for w in warns) == 1


def test_both_null_shares_no_reading(tmp_path: Path) -> None:
    r, warns = _trip(tmp_path, tripwire__tripped=False, tripwire__current=None, tripwire__previous=None)
    assert r["value"] is None and r["display"] == MSG and r["note"] == MSG
    assert sum(MSG in w for w in warns) == 1


def test_both_shares_present_keeps_tripped(tmp_path: Path) -> None:  # guard
    r, warns = _trip(tmp_path, tripwire__tripped=True)
    assert r["value"] is True
    assert not any(MSG in w for w in warns)


def test_both_shares_present_keeps_not_tripped(tmp_path: Path) -> None:  # guard
    r, warns = _trip(tmp_path, tripwire__tripped=False)
    assert r["value"] is False
    assert not any(MSG in w for w in warns)


# ---- item 2 -------------------------------------------------------------------------------

_ROWS = "| H1 | a | b | c | e | s | d | 2026-12-01 |\n"


@pytest.mark.parametrize("bad", ["", "0001-01-01T00:00:00+05:00", "9999-12-31T23:59:59-05:00"])
def test_bad_now_exits_2_with_message_no_traceback(tmp_path: Path, bad: str) -> None:
    proc = run(tmp_path / "o", registers=regs(tmp_path / "r.md", _ROWS), now=bad)
    assert proc.returncode == 2, (proc.returncode, proc.stderr)
    assert proc.stderr.strip() != ""
    assert "Traceback" not in proc.stderr
    assert "now" in proc.stderr.lower()


def test_valid_now_still_runs(tmp_path: Path) -> None:  # guard
    ok_run(tmp_path / "o", registers=regs(tmp_path / "r.md", _ROWS), now="2026-12-02T23:59:59Z")


# ---- item 3 -------------------------------------------------------------------------------


@pytest.mark.parametrize("ragged", ["| HRAG | a | b | c |\n", "| HRAG | a | b | c | e | s | d | 2026-12-01 | extra |\n"])
def test_ragged_hold_row_makes_t8_no_reading(tmp_path: Path, ragged: str) -> None:
    rows = "| H1 | a | b | c | e | s | d | 2026-11-01 |\n" + ragged
    out = tmp_path / "o"
    ok_run(out, registers=regs(tmp_path / "r.md", rows))
    data = load(out, "scorecard")
    t8 = by_id(data)["t8"]
    assert t8["value"] is None
    assert t8["display"] == "no reading yet" and t8["status"] == "no reading yet"
    ws = warnings(data)
    assert any("HRAG" in w for w in ws)
    assert not any("H1" in w for w in ws)


def test_well_formed_holds_still_read(tmp_path: Path) -> None:  # guard
    rows = "| H1 | a | b | c | e | s | d | 2026-11-01 |\n| H2 | a | b | c | e | s | d | 2026-12-30 |\n"
    out = tmp_path / "o"
    ok_run(out, registers=regs(tmp_path / "r.md", rows))
    t8 = by_id(load(out, "scorecard"))["t8"]
    assert t8["value"] == 1 and t8["status"] == "reading"
