"""Offline tests for scripts/owner_questions.py (synthetic transcripts)."""
import importlib.util
import json
from pathlib import Path

_spec = importlib.util.spec_from_file_location(
    "owner_questions", Path(__file__).resolve().parent.parent / "scripts" / "owner_questions.py"
)
oq = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(oq)


def _rec(ts, sid, name, inp):
    return json.dumps({"type": "assistant", "timestamp": ts, "sessionId": sid,
                       "message": {"content": [{"type": "tool_use", "name": name, "input": inp}]}})


def _write(tmp_path):
    lines = [
        _rec("2026-12-01T10:00:00Z", "s1", oq.WRAP_UP, {"recap": "r", "ask": "Approve push?"}),
        _rec("2026-12-01T10:01:00Z", "s1", oq.WRAP_UP, {"recap": "r"}),
        _rec("2026-12-01T10:02:00Z", "s1", oq.WRAP_UP, {"recap": "r", "ask": "  "}),
        _rec("2026-12-02T10:00:00Z", "s1", oq.ASK,
             {"questions": [{"question": "Which browser?"}, {"question": "Which lane?"}]}),
        "{not json mcp__ccd_turn__wrap_up",
        _rec("2026-12-20T09:00:00Z", "s2", oq.WRAP_UP, {"ask": "x" * 300}),
    ]
    (tmp_path / "a.jsonl").write_text("\n".join(lines) + "\n")


def test_all_rows(tmp_path):
    _write(tmp_path)
    rows = oq.collect(tmp_path, "", None)
    assert [r["question"][:6] for r in rows] == ["Approv", "Which ", "Which ", "xxxxxx"]
    assert {r["tool"] for r in rows} == {oq.WRAP_UP, oq.ASK}
    assert len(rows[-1]["question"]) == oq.MAX_LEN


def test_since_and_session(tmp_path):
    _write(tmp_path)
    assert len(oq.collect(tmp_path, "2026-12-02", None)) == 3
    assert len(oq.collect(tmp_path, "", "s2")) == 1


def test_cli_output(tmp_path, capsys):
    _write(tmp_path)
    assert oq.main(["--projects-dir", str(tmp_path), "--since", "2026-12-02", "--json"]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["total"] == 3
    assert set(out["questions"][0]) == {"timestamp", "session", "tool", "question"}
    oq.main(["--projects-dir", str(tmp_path)])
    assert capsys.readouterr().out.strip().endswith("total: 4")
