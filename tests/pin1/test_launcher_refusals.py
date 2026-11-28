"""PIN-1 spec item 3: every refusal exits 78 and never runs any stub."""

from __future__ import annotations

import json
import os

import pytest

from .conftest import COMMIT, OTHER_COMMIT, make_install, pin_for, snapshot

PREFIX = "subagent-mcp launcher: refused:"
LOGGING_STUB = '#!/bin/sh\necho ran > "$PIN1_RECORD"\n'


def assert_refused(env, r):
    assert r.returncode == 78, (r.returncode, r.stderr)
    assert r.stderr.startswith(PREFIX), r.stderr
    assert len(r.stderr.strip().splitlines()) == 1, r.stderr
    assert r.stdout == ""
    assert not env.record.exists(), "install stub was run"
    assert not env.home_record.exists(), "~/.local/bin stub was run"


def test_missing_served_json(env):
    env.served.unlink()
    assert_refused(env, env.run())


def test_unreadable_served_json(env):
    env.served.chmod(0o000)
    try:
        if os.access(env.served, os.R_OK):  # running as root
            pytest.skip("root can read anything")
        r = env.run()
    finally:
        env.served.chmod(0o644)
    assert_refused(env, r)


@pytest.mark.parametrize("body", ["", "{not json", "null", "[]", '["commit"]', '"str"', "42"])
def test_bad_json_or_not_object(env, body):
    env.served.write_text(body)
    assert_refused(env, env.run())


@pytest.mark.parametrize(
    "commit",
    ["abc1234", "A" * 39 + "1", "a" * 41, "a" * 39 + "G", "", "a" * 39, None, 123],
)
def test_bad_commit(env, commit):
    data = pin_for(env.root, COMMIT)
    data["commit"] = commit
    env.served.write_text(json.dumps(data))
    assert_refused(env, env.run())


@pytest.mark.parametrize("field", ["commit", "install_path", "python"])
def test_missing_field(env, field):
    data = pin_for(env.root, COMMIT)
    del data[field]
    env.served.write_text(json.dumps(data))
    assert_refused(env, env.run())


def test_uppercase_commit_even_if_dir_matches(env):
    up = "A" * 39 + "1"
    make_install(env.root, up)
    env.served.write_text(json.dumps(pin_for(env.root, up)))
    assert_refused(env, env.run())


def test_forty_one_char_commit_even_if_dir_matches(env):
    long = "a" * 41
    make_install(env.root, long)
    env.served.write_text(json.dumps(pin_for(env.root, long)))
    assert_refused(env, env.run())


def test_install_path_other_directory(env):
    make_install(env.root, OTHER_COMMIT)
    other = env.root / "installs" / OTHER_COMMIT
    env.write_pin(install_path=str(other), python=str(other / "venv" / "bin" / "python"))
    assert_refused(env, env.run())


def test_install_path_outside_root(env):
    elsewhere = env.tmp / "elsewhere" / "installs" / COMMIT
    (elsewhere / "venv" / "bin").mkdir(parents=True)
    (elsewhere / "venv" / "bin" / "python").write_text("#!/bin/sh\n")
    ep = elsewhere / "venv" / "bin" / "subagent-mcp"
    ep.write_text(LOGGING_STUB)
    ep.chmod(0o755)
    env.write_pin(
        install_path=str(elsewhere), python=str(elsewhere / "venv" / "bin" / "python")
    )
    assert_refused(env, env.run())


def test_install_path_dotdot_escape(env):
    make_install(env.root, OTHER_COMMIT)
    sneaky = f"{env.root}/installs/{COMMIT}/../{OTHER_COMMIT}"
    env.write_pin(install_path=sneaky, python=f"{sneaky}/venv/bin/python")
    assert_refused(env, env.run())


def test_install_dir_is_symlink_to_outside(env):
    outside = env.tmp / "outside"
    (outside / "venv" / "bin").mkdir(parents=True)
    (outside / "venv" / "bin" / "python").write_text("#!/bin/sh\n")
    ep = outside / "venv" / "bin" / "subagent-mcp"
    ep.write_text(LOGGING_STUB)
    ep.chmod(0o755)
    link_commit = "c" * 39 + "3"
    (env.root / "installs" / link_commit).symlink_to(outside)
    env.commit = link_commit
    env.write_pin()
    assert_refused(env, env.run())


def test_python_mismatch(env):
    inst = env.root / "installs" / COMMIT
    env.write_pin(python=str(inst / "venv" / "bin" / "python3"))
    assert_refused(env, env.run())


def test_python_elsewhere(env):
    env.write_pin(python="/usr/bin/python3")
    assert_refused(env, env.run())


def test_entry_point_missing(env):
    (env.root / "installs" / COMMIT / "venv" / "bin" / "subagent-mcp").unlink()
    assert_refused(env, env.run())


def test_entry_point_not_executable(env):
    (env.root / "installs" / COMMIT / "venv" / "bin" / "subagent-mcp").chmod(0o644)
    assert_refused(env, env.run())


def test_install_dir_absent(env):
    absent = "d" * 39 + "4"
    env.commit = absent
    env.write_pin()
    assert_refused(env, env.run())


def test_refusal_never_falls_back_to_home_stub(env):
    env.served.unlink()
    assert_refused(env, env.run())


def test_refusal_writes_nothing(env):
    env.served.write_text("{bad")
    before = snapshot(env.root, env.home)
    assert_refused(env, env.run())
    assert snapshot(env.root, env.home) == before


def test_refusal_names_a_reason(env):
    env.served.unlink()
    r = env.run()
    assert_refused(env, r)
    assert r.stderr.strip()[len(PREFIX) :].strip() != ""
