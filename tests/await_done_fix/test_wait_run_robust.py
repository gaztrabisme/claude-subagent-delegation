"""AWAIT-DONE-FIX 2 and 4: wait-run refuses non-plain run ids and survives bad done files."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from subagent import config
from subagent.runs import done_file_path

from ..conftest import make_settings

CODE = "import sys; from subagent.cli import main; sys.exit(main(sys.argv[1:]))"
PLAIN = "run-0123456789ab"


@pytest.fixture
def env(tmp_path, monkeypatch):
    settings = make_settings(tmp_path)
    cfg = tmp_path / "subagent.toml"
    monkeypatch.setenv(config.CONFIG_ENV, str(cfg))
    done = Path(settings.session_root) / "done"
    done.mkdir(parents=True, exist_ok=True, mode=0o700)
    return settings, cfg, done


def _run(cfg, *args, timeout=2):
    argv = [sys.executable, "-c", CODE, "wait-run", *args, "--timeout", str(timeout)]
    return subprocess.run(argv, capture_output=True, text=True, timeout=60,
                          env={**os.environ, config.CONFIG_ENV: str(cfg)})


def _clean_error(proc):
    assert proc.returncode not in (0, 124), (proc.returncode, proc.stdout, proc.stderr)
    assert "Traceback" not in proc.stderr, proc.stderr


def _view(state="completed"):
    return json.dumps({"run_id": "x", "agent_id": "a", "state": state, "usage": {}})


def test_plain_run_id_still_works(env):
    settings, cfg, done = env
    (done / f"{PLAIN}.json").write_text(_view(), encoding="utf-8")
    proc = _run(cfg, PLAIN, "--json")
    assert proc.returncode == 0, proc.stderr
    assert json.loads(proc.stdout)["state"] == "completed"


@pytest.mark.parametrize("kind", ["dotdot", "absolute", "slash", "empty", "bare_dotdot"])
def test_wait_run_refuses_a_non_plain_run_id(env, tmp_path, kind):
    settings, cfg, done = env
    root = Path(settings.session_root)
    decoy = root / "x.json"
    decoy.write_text(_view(), encoding="utf-8")
    outside = tmp_path / "outside.json"
    outside.write_text(_view(), encoding="utf-8")
    (done / "b").mkdir(exist_ok=True)
    (done / "b" / "c.json").write_text(_view(), encoding="utf-8")
    run_id = {"dotdot": "../x", "absolute": str(tmp_path / "outside"), "slash": "b/c",
              "empty": "", "bare_dotdot": ".."}[kind]
    proc = _run(cfg, run_id, "--json")
    _clean_error(proc)
    assert '"state"' not in proc.stdout, "read a file outside done/"


@pytest.mark.parametrize("run_id", ["../x", "/tmp/x", "a/b", "", ".."])
def test_done_file_path_refuses_a_non_plain_run_id(tmp_path, run_id):
    with pytest.raises(Exception):  # noqa: B017 - the refusal type is not pinned
        done_file_path(tmp_path, run_id)


def test_done_file_path_plain_id_is_inside_done(tmp_path):
    path = done_file_path(tmp_path, PLAIN)
    assert path == tmp_path.resolve() / "done" / f"{PLAIN}.json"


@pytest.mark.skipif(hasattr(os, "geteuid") and os.geteuid() == 0, reason="root reads anything")
def test_unreadable_done_file_is_a_clean_error(env):
    _, cfg, done = env
    f = done / f"{PLAIN}.json"
    f.write_text(_view(), encoding="utf-8")
    f.chmod(0o000)
    try:
        _clean_error(_run(cfg, PLAIN))
    finally:
        f.chmod(0o600)


def test_directory_in_the_files_place_is_a_clean_error(env):
    _, cfg, done = env
    (done / f"{PLAIN}.json").mkdir()
    _clean_error(_run(cfg, PLAIN))


@pytest.mark.parametrize("body", ["null", "[]", "5"])
def test_non_object_json_is_a_clean_error(env, body):
    _, cfg, done = env
    (done / f"{PLAIN}.json").write_text(body, encoding="utf-8")
    _clean_error(_run(cfg, PLAIN))


@pytest.mark.parametrize("value", ["nan", "inf", "-1"])
def test_bad_timeout_is_rejected_at_parse_time(env, value):
    _, cfg, done = env
    (done / f"{PLAIN}.json").write_text(_view(), encoding="utf-8")
    argv = [sys.executable, "-c", CODE, "wait-run", PLAIN, "--timeout", value]
    proc = subprocess.run(argv, capture_output=True, text=True, timeout=30,
                          env={**os.environ, config.CONFIG_ENV: str(cfg)})
    assert proc.returncode == 2, (proc.returncode, proc.stdout, proc.stderr)
    assert "Traceback" not in proc.stderr
    assert "usage" in proc.stderr.lower()
