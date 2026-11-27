"""G1k section B (item 3): non-regular `agent-*.jsonl` entries are skipped with a warning."""

from __future__ import annotations

import importlib.util
import json
import os
import threading
from pathlib import Path
from typing import Any

import pytest

from tests.m0._synth import assistant_record, make_usage

REPO_ROOT = Path(__file__).resolve().parents[2]
SCRIPT_PATH = REPO_ROOT / "scripts" / "coord_meter.py"
START = "2026-11-25T09:00:00Z"
END = "2026-11-25T11:00:00Z"
NORMAL = 123
GOOD = 5


@pytest.fixture
def cm() -> Any:
    spec = importlib.util.spec_from_file_location("coord_meter", SCRIPT_PATH)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _write(path: Path, out_tokens: int, msg_id: str = "m") -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    rec = assistant_record(uuid=msg_id, timestamp="2026-11-25T10:00:00Z", msg_id=msg_id,
                           usage=make_usage(input_tokens=1, output_tokens=out_tokens))
    path.write_text(json.dumps(rec) + "\n", encoding="utf-8")


def _setup(tmp_path: Path) -> tuple[Path, Path]:
    projects = tmp_path / "projects"
    _write(projects / "s1.jsonl", NORMAL)
    _write(projects / "s1" / "subagents" / "agent-good.jsonl", GOOD, msg_id="g")
    return projects, projects / "s1" / "subagents"


def _go(cm: Any, projects: Path, capsys: pytest.CaptureFixture[str]) -> tuple[int, str, str]:
    argv = ["--projects-dir", str(projects), "--session", "s1", "--start", START, "--end", END]
    try:
        code = int(cm.main(argv))
    except SystemExit as exc:
        code = int(exc.code) if isinstance(exc.code, int) else 1
    cap = capsys.readouterr()
    return code, cap.out, cap.err


def _check(code: int, out: str, err: str, name: str) -> None:
    assert code == 0, err
    assert json.loads(out)["total"]["tokens"]["output"] == NORMAL + GOOD
    assert name in err and "warn" in err.lower()


def test_control_regular_agent_file_counts(cm, tmp_path, capsys):
    # guard: passes on the current code as well
    projects, _ = _setup(tmp_path)
    code, out, _err = _go(cm, projects, capsys)
    assert code == 0
    assert json.loads(out)["total"]["tokens"]["output"] == NORMAL + GOOD


def test_broken_symlink_is_skipped_with_warning(cm, tmp_path, capsys):
    projects, subs = _setup(tmp_path)
    os.symlink(tmp_path / "nowhere.jsonl", subs / "agent-broken.jsonl")
    _check(*_go(cm, projects, capsys), "agent-broken.jsonl")


def test_directory_named_like_agent_file_is_skipped_with_warning(cm, tmp_path, capsys):
    projects, subs = _setup(tmp_path)
    (subs / "agent-dir.jsonl").mkdir()
    _check(*_go(cm, projects, capsys), "agent-dir.jsonl")


def test_fifo_is_skipped_with_warning_and_never_opened(cm, tmp_path, capsys):
    projects, subs = _setup(tmp_path)
    fifo = subs / "agent-fifo.jsonl"
    os.mkfifo(fifo)
    # A reader that opens the fifo would block forever; this writer thread lets a
    # (wrong) read finish so the test fails instead of hanging.
    def _unblock() -> None:
        try:
            fd = os.open(fifo, os.O_WRONLY)
            os.close(fd)
        except OSError:
            pass
    threading.Thread(target=_unblock, daemon=True).start()
    _check(*_go(cm, projects, capsys), "agent-fifo.jsonl")


def test_symlink_inside_projects_to_directory_is_skipped_with_warning(cm, tmp_path, capsys):
    projects, subs = _setup(tmp_path)
    (projects / "realdir").mkdir()
    os.symlink(projects / "realdir", subs / "agent-linkdir.jsonl")
    _check(*_go(cm, projects, capsys), "agent-linkdir.jsonl")
