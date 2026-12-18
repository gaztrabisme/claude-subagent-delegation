"""Offline tests for scripts/gate_on_done.py."""
from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "gate_on_done.py"
spec = importlib.util.spec_from_file_location("gate_on_done", SCRIPT)
gate = importlib.util.module_from_spec(spec)
spec.loader.exec_module(gate)


def _done(tmp_path: Path, run: str = "r1") -> None:
    d = tmp_path / "done"
    d.mkdir(parents=True, exist_ok=True)
    (d / f"{run}.json").write_text("{}")


def _run(tmp_path: Path, cmd: str, *extra: str, timeout: str = "5") -> int:
    return gate.main(
        ["--run", "r1", "--gate", cmd, "--sessions-dir", str(tmp_path),
         "--timeout", timeout, "--poll", "0.05", *extra]
    )


def _record(tmp_path: Path) -> dict:
    return json.loads((tmp_path / "gates" / "r1.json").read_text())


def _py(code: str) -> str:
    return f"{sys.executable} -c \"{code}\""


def test_pass(tmp_path):
    _done(tmp_path)
    assert _run(tmp_path, _py("print('ok')")) == 0
    rec = _record(tmp_path)
    assert rec["verdict"] == "PASS" and rec["exit_code"] == 0
    assert rec["tail"] == ["ok"]
    assert isinstance(rec["devfs_count"], int)
    assert "matched" not in rec and rec["finished_at"]


def test_fail_exit_code(tmp_path):
    _done(tmp_path)
    assert _run(tmp_path, _py("import sys; sys.exit(3)")) == 1
    rec = _record(tmp_path)
    assert rec["verdict"] == "FAIL" and rec["exit_code"] == 3


def test_expect_match_and_miss(tmp_path):
    _done(tmp_path)
    assert _run(tmp_path, _py("print('12 passed')"), "--expect", r"\d+ passed") == 0
    assert _record(tmp_path)["matched"] is True
    assert _run(tmp_path, _py("print('nothing')"), "--expect", r"\d+ passed") == 1
    rec = _record(tmp_path)
    assert rec["matched"] is False and rec["verdict"] == "FAIL"
    assert rec["exit_code"] == 0


def test_tail_is_last_20_lines(tmp_path):
    _done(tmp_path)
    assert _run(tmp_path, _py("print('\\\\n'.join(map(str, range(50))))")) == 0
    tail = _record(tmp_path)["tail"]
    assert len(tail) == 20 and tail[-1] == "49"


def test_timeout(tmp_path):
    assert _run(tmp_path, _py("print(1)"), timeout="0.2") == 124
    assert not (tmp_path / "gates" / "r1.json").exists()


def test_no_environment_values_printed(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("SECRET_TOKEN", "s3cr3t-value")
    _done(tmp_path)
    _run(tmp_path, _py("import os; print(os.environ.get('SECRET_TOKEN'))"))
    assert "s3cr3t-value" not in capsys.readouterr().out
    assert _record(tmp_path)["tail"] == ["None"]


def test_failures_in_summary_fail_even_if_expect_matches(tmp_path):
    _done(tmp_path)
    rc = _run(tmp_path, _py("print('11 failed, 41 passed in 1.76s')"), "--expect", " passed")
    rec = _record(tmp_path)
    assert rc == 1 and rec["verdict"] == "FAIL" and rec["failures_seen"] is True
