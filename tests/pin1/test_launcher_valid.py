"""PIN-1 spec items 1, 2, 4, 5: the launcher runs a valid pin."""

from __future__ import annotations

import json
import os

from .conftest import COMMIT, LAUNCHER, make_install, pin_for, snapshot


def record(env) -> list[str]:
    return env.record.read_text().splitlines()


def make_default_root(env) -> None:
    default_root = env.home / ".subagent-mcp" / "sessions"
    default_root.mkdir(parents=True)
    make_install(default_root, COMMIT)
    (default_root / "served.json").write_text(json.dumps(pin_for(default_root, COMMIT)))


def test_launcher_script_exists():
    assert LAUNCHER.is_file(), f"missing {LAUNCHER}"


def test_valid_pin_runs_stub_with_marker(env):
    r = env.run()
    assert r.returncode == 0, r.stderr
    assert env.record.exists()
    assert f"COMMIT={COMMIT}" in record(env)
    assert r.stdout == ""


def test_args_passed_exactly(env):
    args = ["--", "-x", "two words", "it's", 'say "hi"', "", "--flag=a b", "$HOME", "*"]
    r = env.run(*args)
    assert r.returncode == 0, r.stderr
    lines = record(env)
    assert lines[0] == f"ARGC={len(args)}"
    assert lines[1 : 1 + len(args)] == [f"ARG={a}" for a in args]


def test_no_args(env):
    r = env.run()
    assert r.returncode == 0
    assert record(env)[0] == "ARGC=0"


def test_marker_overrides_inherited_value(env):
    r = env.run(env_override={"SUBAGENT_SERVED_COMMIT": "f" * 40})
    assert r.returncode == 0
    assert f"COMMIT={COMMIT}" in record(env)


def test_env_file_sourced_and_exported(env):
    r = env.run()
    assert r.returncode == 0
    assert "ENVVAR=fromfile" in record(env)


def test_env_file_override_path(env):
    alt = env.tmp / "alt.env"
    alt.write_text("PIN1_FROM_ENVFILE=altfile\n")
    r = env.run(env_override={"SUBAGENT_ENV_FILE": str(alt)})
    assert r.returncode == 0
    assert "ENVVAR=altfile" in record(env)


def test_env_file_values_not_printed(env):
    env.envfile.write_text("PIN1_FROM_ENVFILE=topsecretvalue123\n")
    r = env.run()
    assert r.returncode == 0
    assert "topsecretvalue123" not in r.stdout + r.stderr


def test_missing_env_file_warns_and_continues(env):
    env.envfile.unlink()
    r = env.run()
    assert r.returncode == 0, r.stderr
    assert env.record.exists()
    assert r.stderr.strip() != ""
    assert r.stdout == ""
    assert "refused:" not in r.stderr
    assert "ENVVAR=fromfile" not in record(env)


def test_unreadable_env_file_warns_and_continues(env):
    env.envfile.chmod(0o000)
    try:
        if os.access(env.envfile, os.R_OK):  # running as root
            return
        r = env.run()
    finally:
        env.envfile.chmod(0o644)
    assert r.returncode == 0, r.stderr
    assert env.record.exists()
    assert r.stderr.strip() != ""
    assert "refused:" not in r.stderr


def test_session_root_default(env):
    make_default_root(env)
    env.served.unlink()  # the override root has no pin: success means the default was used
    r = env.run(use_root_env=False)
    assert r.returncode == 0, r.stderr
    assert env.record.exists()


def test_session_root_empty_means_default(env):
    make_default_root(env)
    r = env.run(use_root_env=False, env_override={"SUBAGENT_SESSION_ROOT": ""})
    assert r.returncode == 0, r.stderr
    assert env.record.exists()


def test_session_root_override_beats_default(env):
    default_root = env.home / ".subagent-mcp" / "sessions"
    default_root.mkdir(parents=True)
    (default_root / "served.json").write_text("not json")
    r = env.run()
    assert r.returncode == 0, r.stderr
    assert env.record.exists()


def test_default_root_missing_pin_refuses(env):
    r = env.run(use_root_env=False)
    assert r.returncode == 78
    assert r.stderr.startswith("subagent-mcp launcher: refused:")
    assert not env.record.exists()
    assert not env.home_record.exists()


def test_nothing_written_except_record(env):
    before = snapshot(env.root, env.home)
    r = env.run("--", "a b")
    assert r.returncode == 0, r.stderr
    assert snapshot(env.root, env.home) == before
    assert env.record.exists()
    assert not env.home_record.exists()
