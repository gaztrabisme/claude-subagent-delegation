"""scripts/package_retro.py on small offline fixtures."""

import datetime as dt
import importlib.util
import json
import sys
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "package_retro.py"
spec = importlib.util.spec_from_file_location("package_retro", SCRIPT)
pr = importlib.util.module_from_spec(spec)
sys.modules["package_retro"] = pr
spec.loader.exec_module(pr)

DECISIONS = """# Decisions

## 2026-12-10 first day
- 09:00: G10 tests locked abc (Sonnet; 8 tests)
- 10:00: G10-A1 accepted k4-g10 111 (kit ok)
- 11:00: G10 deepseek pass REJECT: one HIGH bypass; SV-84 A1 accepted into branch
- 12:00: G10 A2 round built; G14-A1 tests locked
- 13:00: G10 DESIGN accepted for the next round
- 23:30: G10 Opus sign-off: REJECT. HIGH F1 and HIGH F2 reproduced. SV84-A5 REJECT on docs
- 01:10: G10 SIGNED OFF (gate)
- 02:00: SV-84 REJECT before anything accepted
"""


def write(tmp_path, name, rec):
    (tmp_path / name).write_text(json.dumps(rec))


def test_rounds_rejects_and_escapes(tmp_path):
    f = tmp_path / "d.md"
    f.write_text(DECISIONS)
    rep = pr.build("G10", f, tmp_path / "none", dt.datetime(2026, 12, 11, 12, 0))
    assert rep["rounds"]["names"] == ["A1", "A2"]
    assert rep["rounds"]["reject_verdicts"] == 2
    esc = rep["escaped_defects"]
    assert esc["reject_after_accepted"] == 2
    assert esc["high_mentions"] == 3  # 1 + 2; the SV84 REJECT is another package's
    assert [e["line"] for e in esc["entries"]] == [6, 8] or len(esc["entries"]) == 2


def test_hours_use_rollover_and_flag_ambiguity(tmp_path):
    f = tmp_path / "d.md"
    f.write_text(DECISIONS)
    h = pr.build("G10", f, tmp_path / "none", dt.datetime(2026, 12, 11, 12, 0))["hours"]
    assert h["hours"] == 16.17  # 09:00 on the 10th to 01:10 on the 11th
    assert h["ambiguous"] is True and not h["open"]


def test_open_package_measures_to_now(tmp_path):
    f = tmp_path / "d.md"
    f.write_text(DECISIONS)
    h = pr.build("G14", f, tmp_path / "none", dt.datetime(2026, 12, 10, 18, 0))["hours"]
    assert h["open"] is True and h["hours"] == 6.0


def test_sv_tag_forms_and_accepted_exclusion(tmp_path):
    f = tmp_path / "d.md"
    f.write_text(DECISIONS)
    rep = pr.build("SV-84", f, tmp_path / "none", dt.datetime(2026, 12, 11, 12, 0))
    assert rep["package"] == "SV84"
    assert rep["rounds"]["names"] == ["A1", "A5"]
    # the 23:30 REJECT (docs) follows an accepted entry; the 02:00 one follows it too
    assert rep["rounds"]["reject_verdicts"] == 2


def test_design_accepted_is_not_acceptance(tmp_path):
    f = tmp_path / "d.md"
    f.write_text("## 2026-12-10\n- 09:00: G11 DESIGN accepted\n- 10:00: G11 REJECT HIGH x\n")
    rep = pr.build("G11", f, tmp_path / "none", dt.datetime(2026, 12, 10, 12, 0))
    assert rep["escaped_defects"]["reject_after_accepted"] == 0
    assert rep["hours"]["hours"] is None


def test_worker_tokens_by_workspace(tmp_path):
    sess = tmp_path / "done"
    sess.mkdir()
    rec = {"run_id": "r1", "lane": "gpubox", "elapsed_seconds": 10.5, "state": "completed",
           "usage": {"total": 1000, "steps": 4}, "task": "work in adlc-kit-wt/k4-g10/tools"}
    write(sess, "a.json", rec)
    write(sess, "b.json", {**rec, "run_id": "r2", "usage": {"total": 500, "steps": 2}})
    write(sess, "c.json", {**rec, "run_id": "r3", "task": "in k4-g100/x"})
    (sess / "bad.json").write_text("{not json")
    lanes = pr.sessions_for("G10", sess)
    assert lanes["gpubox"]["tokens"] == 1500 and lanes["gpubox"]["steps"] == 6
    assert len(lanes["gpubox"]["runs"]) == 2 and lanes["gpubox"]["seconds"] == 21.0


def test_cli_json_and_claude_not_attributable(tmp_path, capsys):
    f = tmp_path / "d.md"
    f.write_text(DECISIONS)
    assert pr.main(["G10", "--json", "--decisions", str(f), "--sessions-dir", str(tmp_path)]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["tokens"]["claude_subagents"].startswith("not attributable")
    assert pr.main(["G10", "--decisions", str(f), "--sessions-dir", str(tmp_path)]) == 0
    assert "REJECT verdicts" in capsys.readouterr().out


def test_full_date_entries_are_certain(tmp_path):
    f = tmp_path / "d.md"
    f.write_text("- 2026-12-10 23:00: G12 tests locked x\n- 2026-12-12 01:00: G12 SIGNED OFF\n")
    h = pr.build("G12", f, tmp_path / "none", dt.datetime(2026, 12, 20))["hours"]
    assert h["hours"] == 26.0 and h["ambiguous"] is False


def test_trace_workspace_wins_over_text(tmp_path):
    sess = tmp_path / "done"
    sess.mkdir()
    rec = {"run_id": "r9", "lane": "gpubox", "usage": {"total": 7, "steps": 1}, "task": "k4-g10"}
    write(sess, "r9.json", rec)
    trace = tmp_path / "trace.jsonl"
    trace.write_text(json.dumps({"kind": "run", "run_id": "r9", "workspace": "/x/k4-g14"}) + "\n")
    assert pr.sessions_for("G10", sess, trace) == {}
    assert pr.sessions_for("G14", sess, trace)["gpubox"]["tokens"] == 7
