"""G1m items 1 and 2: t8 reads the UTC date of --now, and an undated hold gives no reading."""

from __future__ import annotations

from pathlib import Path

import pytest

if not (Path(__file__).resolve().parents[2] / "scripts/owner_dashboard.py").is_file():
    pytest.skip("Private owner dashboard omitted from the public export", allow_module_level=True)

from tests.owner_dash_g7._helpers import H8, by_id, load, ok_run, regs, run, warnings


def _holds_with_now(tmp_path: Path, now: str) -> dict:
    rows = (
        "| HA | a | b | c | e | s | d | 2026-12-01 |\n"
        "| HB | a | b | c | e | s | d | 2026-12-02 |\n"
        "| HC | a | b | c | e | s | d | 2026-12-03 |\n"
    )
    out = tmp_path / "o"
    ok_run(out, registers=regs(tmp_path / "r.md", rows), now=now)
    return by_id(load(out, "holds"))


def test_positive_offset_uses_utc_date_earlier_than_local(tmp_path: Path) -> None:
    # 2026-12-03T05:00+09:00 is 2026-12-02T20:00Z: UTC date 2026-12-02.
    h = _holds_with_now(tmp_path, "2026-12-03T05:00:00+09:00")
    assert h["HA"]["overdue"] is True
    assert h["HB"]["overdue"] is False  # review by == today (UTC): not overdue
    assert h["HC"]["overdue"] is False


def test_negative_offset_uses_utc_date_later_than_local(tmp_path: Path) -> None:
    # 2026-12-02T23:00-05:00 is 2026-12-03T04:00Z: UTC date 2026-12-03.
    h = _holds_with_now(tmp_path, "2026-12-02T23:00:00-05:00")
    assert h["HA"]["overdue"] is True
    assert h["HB"]["overdue"] is True  # overdue only on the UTC reading
    assert h["HC"]["overdue"] is False


def test_utc_z_form_unchanged(tmp_path: Path) -> None:
    h = _holds_with_now(tmp_path, "2026-12-02T23:59:59Z")
    assert [h[k]["overdue"] for k in ("HA", "HB", "HC")] == [True, False, False]


def test_t8_count_follows_utc_date(tmp_path: Path) -> None:
    rows = "| HB | a | b | c | e | s | d | 2026-12-02 |\n"
    out = tmp_path / "o"
    ok_run(out, registers=regs(tmp_path / "r.md", rows), now="2026-12-02T23:00:00-05:00")
    assert by_id(load(out, "scorecard"))["t8"]["value"] == 1


@pytest.mark.parametrize("bad", ["garbage", "not-a-date", "2026-13-45T00:00:00Z", "2026-12-0X"])
def test_unreadable_now_exits_2_with_message(tmp_path: Path, bad: str) -> None:
    proc = run(tmp_path / "o", registers=regs(tmp_path / "r.md", "| H1 | a | b | c | e | s | d | 2026-12-01 |\n"), now=bad)
    assert proc.returncode == 2, (proc.returncode, proc.stderr)
    assert proc.stderr.strip() != ""
    assert "now" in proc.stderr.lower()


# ---- item 2: undated hold ---------------------------------------------------------------


@pytest.mark.parametrize("cell", ["", "soon", "12/02/2026", "2026-13-45"])
def test_undated_hold_makes_t8_no_reading(tmp_path: Path, cell: str) -> None:
    rows = f"| H9 | a | b | c | e | s | d | {cell} |\n"
    out = tmp_path / "o"
    ok_run(out, registers=regs(tmp_path / "r.md", rows))
    data = load(out, "scorecard")
    t8 = by_id(data)["t8"]
    assert t8["value"] is None
    assert t8["display"] == "no reading yet" and t8["status"] == "no reading yet"
    assert any("H9" in w for w in warnings(data))


def test_undated_hold_among_overdue_ones_still_no_reading(tmp_path: Path) -> None:
    rows = (
        "| H1 | a | b | c | e | s | d | 2026-11-01 |\n"
        "| H2 | a | b | c | e | s | d |  |\n"
        "| H3 | a | b | c | e | s | d | 2026-12-30 |\n"
    )
    out = tmp_path / "o"
    ok_run(out, registers=regs(tmp_path / "r.md", rows))
    data = load(out, "scorecard")
    t8 = by_id(data)["t8"]
    assert t8["value"] is None and t8["status"] == "no reading yet"
    ws = warnings(data)
    assert any("H2" in w for w in ws)
    assert not any("H1" in w or "H3" in w for w in ws)


def test_all_dated_holds_still_read(tmp_path: Path) -> None:  # guard
    rows = "| H1 | a | b | c | e | s | d | 2026-11-01 |\n| H2 | a | b | c | e | s | d | 2026-12-30 |\n"
    out = tmp_path / "o"
    ok_run(out, registers=regs(tmp_path / "r.md", rows))
    t8 = by_id(load(out, "scorecard"))["t8"]
    assert t8["value"] == 1 and t8["status"] == "reading"


def test_header_constant_is_eight_columns() -> None:  # guard on the helper header used here
    assert H8.endswith("review by |")
