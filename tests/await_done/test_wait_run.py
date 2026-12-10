"""AWAIT-DONE: `subagent wait-run RUN_ID [--timeout S] [--json]` polls the completion file."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

from subagent import cli, config

from ..conftest import make_settings

VIEWS = {
    "completed": ({"state": "completed", "finish_reason": "end_turn"}, 0),
    "completed_unverified": ({"state": "completed_unverified", "finish_reason": "end_turn"}, 1),
    "failed": ({"state": "failed", "finish_reason": "error"}, 1),
    "timeout": ({"state": "failed", "finish_reason": "timeout"}, 1),
    "cancelled": ({"state": "cancelled", "finish_reason": "cancelled"}, 1),
}


@pytest.fixture
def env(tmp_path, monkeypatch):
    settings = make_settings(tmp_path)
    cfg = tmp_path / "subagent.toml"
    monkeypatch.setenv(config.CONFIG_ENV, str(cfg))
    done = Path(settings.session_root) / "done"
    done.mkdir(parents=True, exist_ok=True)
    return settings, cfg, done


def _write(done: Path, run_id: str, view: dict) -> None:
    full = {"run_id": run_id, "agent_id": "a1", "usage": {}, "result": "x", **view}
    tmp = done / f".{run_id}.tmp"
    tmp.write_text(json.dumps(full), encoding="utf-8")
    os.replace(tmp, done / f"{run_id}.json")


@pytest.mark.parametrize("name", list(VIEWS))
def test_exit_codes_for_final_states(env, capsys, name):
    _, _, done = env
    view, code = VIEWS[name]
    _write(done, "run-1", view)
    assert cli.main(["wait-run", "run-1", "--timeout", "5", "--json"]) == code
    printed = json.loads(capsys.readouterr().out)
    assert printed["state"] == view["state"]
    assert printed["run_id"] == "run-1"


def test_plain_output_prints_the_view(env, capsys):
    _, _, done = env
    _write(done, "run-2", VIEWS["completed"][0])
    assert cli.main(["wait-run", "run-2", "--timeout", "5"]) == 0
    assert "completed" in capsys.readouterr().out


def test_timeout_exits_124(env, capsys):
    started = time.monotonic()
    assert cli.main(["wait-run", "never", "--timeout", "1"]) == 124
    assert time.monotonic() - started < 10


def test_waits_for_a_file_that_appears_later(env, capsys):
    _, _, done = env
    threading.Timer(0.8, _write, (done, "late", VIEWS["completed"][0])).start()
    assert cli.main(["wait-run", "late", "--timeout", "10", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["state"] == "completed"


def test_works_from_a_separate_process_with_no_server(env):
    _, cfg, done = env
    code = ("import sys; from subagent.cli import main; sys.exit(main(sys.argv[1:]))")
    child_env = {**os.environ, config.CONFIG_ENV: str(cfg)}
    proc = subprocess.Popen(
        [sys.executable, "-c", code, "wait-run", "bg-1", "--timeout", "20", "--json"],
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, env=child_env)
    time.sleep(1.0)
    assert proc.poll() is None, "wait-run returned before the file existed"
    _write(done, "bg-1", VIEWS["failed"][0])
    out, err = proc.communicate(timeout=20)
    assert proc.returncode == 1, err
    assert json.loads(out)["state"] == "failed"


def test_separate_process_timeout_is_124(env):
    _, cfg, _ = env
    code = ("import sys; from subagent.cli import main; sys.exit(main(sys.argv[1:]))")
    proc = subprocess.run(
        [sys.executable, "-c", code, "wait-run", "none", "--timeout", "1"],
        capture_output=True, text=True, timeout=30,
        env={**os.environ, config.CONFIG_ENV: str(cfg)})
    assert proc.returncode == 124
