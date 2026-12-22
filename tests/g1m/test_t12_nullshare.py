"""G1m item 5: a null machinery share (current or previous) gives no trip-wire reading, shown on the dashboard."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from tests.t12._helpers import CUR, PREV, commit, entry, make_repo, out, pad, repos_file


def _repos(tmp_path: Path, cur: bool, prev: bool) -> Path:
    m = make_repo(tmp_path, "m")
    o = make_repo(tmp_path, "o")
    pad(m, "2026-10-01T12:00:00Z", 1)  # outside both windows so the repo exists
    commit(o, {"x.txt": "x"}, "old", "2026-10-01T12:00:00Z")
    for flag, date in ((prev, PREV), (cur, CUR)):
        if flag:
            pad(m, date, 9)
            commit(o, {"y.txt": date}, "outside", date)
    return repos_file(tmp_path, [entry("m", m), entry("o", o, "outside")])


def _check(t: dict[str, Any], word: str) -> None:
    assert t["tripped"] is None
    assert t["cut_list"] == []
    assert isinstance(t["reason"], str) and t["reason"].strip()
    assert word in t["reason"].lower()


def test_no_commits_in_current_window(tmp_path: Path) -> None:
    d = out(tmp_path, "--threshold", "10", repos=_repos(tmp_path, cur=False, prev=True))
    assert d["machinery"]["machinery_share"] is None
    _check(d["tripwire"], "current")


def test_no_commits_in_previous_window(tmp_path: Path) -> None:
    d = out(tmp_path, "--threshold", "10", repos=_repos(tmp_path, cur=True, prev=False))
    assert d["tripwire"]["previous"] is None
    _check(d["tripwire"], "previous")


def test_no_commits_in_either_window(tmp_path: Path) -> None:
    d = out(tmp_path, "--threshold", "10", repos=_repos(tmp_path, cur=False, prev=False))
    t = d["tripwire"]
    assert t["tripped"] is None and t["cut_list"] == []
    assert isinstance(t["reason"], str) and t["reason"].strip()


def test_both_windows_present_still_reads(tmp_path: Path) -> None:  # guard
    d = out(tmp_path, "--threshold", "10", repos=_repos(tmp_path, cur=True, prev=True))
    t = d["tripwire"]
    assert t["tripped"] is True and t["reason"] is None


@pytest.mark.skipif(not (Path(__file__).resolve().parents[2] / "scripts/owner_dashboard.py").is_file(), reason="Private owner dashboard omitted from the public export")
def test_dashboard_shows_reason_for_null_previous(tmp_path: Path) -> None:  # guard: dashboard already shows a reason
    from tests.g1f._helpers import overhead, row, scorecard, write_json

    reason = "no reading: no commits in the previous window"
    ov = overhead(tripwire__previous=None, tripwire__tripped=None, tripwire__cut_list=[], tripwire__reason=reason)
    data, warns = scorecard(tmp_path / "o", ["--overhead", str(write_json(tmp_path / "ov.json", ov))])
    r = row(data, "t12trip")
    assert r["value"] is None and r["status"] == "no reading yet"
    assert reason in r["display"] or reason in r["note"]
    assert any(reason in w for w in warns)


@pytest.mark.skipif(not (Path(__file__).resolve().parents[2] / "scripts/owner_dashboard.py").is_file(), reason="Private owner dashboard omitted from the public export")
def test_dashboard_shows_reason_for_null_current(tmp_path: Path) -> None:  # guard
    from tests.g1f._helpers import overhead, row, scorecard, write_json

    reason = "no reading: no commits in the current window"
    ov = overhead(tripwire__current=None, tripwire__tripped=None, tripwire__cut_list=[], tripwire__reason=reason)
    data, _ = scorecard(tmp_path / "o", ["--overhead", str(write_json(tmp_path / "ov.json", ov))])
    r = row(data, "t12trip")
    assert r["value"] is None and reason in r["note"]
