"""The launcher runs the pinned python in isolated mode (REVIEW-PIN1-deepseek-r1 BLOCKING 1, NOTE 3, 4)."""

from __future__ import annotations

import os
import re

import pytest

from .conftest import (
    COMMIT,
    LAUNCHER,
    entry_ran,
    install_stubs,
    record,
    replace_with_symlink,
    run,
)

HOSTILE = {
    "PYTHONPATH": "/evil/path:.",
    "PYTHONHOME": "/evil/home",
    "PYTHONSTARTUP": "/evil/startup.py",
    "PYTHONUSERBASE": "/evil/user",
}


def entry_path(env):
    return str(env.root / "installs" / COMMIT / "venv" / "bin" / "subagent-mcp")


def test_the_pinned_python_is_run_with_isolated_mode_and_the_entry_point(env):
    install_stubs(env.root)
    r = run(env, "--stdio", "two words", "")
    assert r.returncode == 0, r.stderr
    rec = record(env)
    assert rec["PYARG"][:2] == ["-I", entry_path(env)], rec["PYARG"]
    assert rec["PYARG"][2:] == ["--stdio", "two words", ""]
    assert rec["PYARGC"] == ["5"]
    assert rec["COMMIT"] == [COMMIT]
    assert not entry_ran(env), "the entry point was exec'd directly, not through the pinned python"
    assert r.stdout == ""


def test_args_survive_the_python_exec_exactly(env):
    install_stubs(env.root)
    args = ["--", "-x", "it's", 'say "hi"', "$HOME", "*", "--flag=a b"]
    r = run(env, *args)
    assert r.returncode == 0, r.stderr
    assert record(env)["PYARG"][2:] == args


def test_python_environment_variables_never_reach_the_pinned_process(env):
    install_stubs(env.root)
    r = run(env, env_override=HOSTILE)
    assert r.returncode == 0, r.stderr
    rec = record(env)
    for name in HOSTILE:
        assert rec[name] == ["<unset>"], (name, rec[name])


def test_python_variables_set_by_the_env_file_are_dropped_too(env):
    install_stubs(env.root)
    env.envfile.write_text(
        "PIN1_FROM_ENVFILE=fromfile\n" + "".join(f"{k}={v}\n" for k, v in HOSTILE.items())
    )
    r = run(env)
    assert r.returncode == 0, r.stderr
    rec = record(env)
    assert rec["FROMFILE"] == ["fromfile"]  # other env-file values still pass through
    for name in HOSTILE:
        assert rec[name] == ["<unset>"], (name, rec[name])


def test_the_python_used_is_the_pinned_one_not_a_path_python(env, tmp_path):
    install_stubs(env.root)
    decoy = tmp_path / "decoybin"
    decoy.mkdir()
    for name in ("python", "python3"):
        stub = decoy / name
        stub.write_text('#!/bin/sh\necho decoy > "$PIN1_OUT/decoy.txt"\nexit 0\n')
        stub.chmod(0o755)
    r = run(env, env_override={"PATH": f"{decoy}:/usr/bin:/bin", "PIN1_OUT": str(env.out)})
    assert r.returncode == 0, r.stderr
    assert env.record.exists()
    assert not (env.out / "decoy.txt").exists()


def test_a_pinned_python_that_is_not_executable_is_refused(env):
    inst = install_stubs(env.root)
    (inst / "venv" / "bin" / "python").chmod(0o644)
    r = run(env)
    assert r.returncode == 78, (r.returncode, r.stderr)
    assert r.stdout == ""
    assert not env.record.exists() and not entry_ran(env)
    assert len(r.stderr.strip().splitlines()) == 1
    assert "python" in r.stderr


def test_the_launcher_never_execs_the_entry_point_itself():
    text = LAUNCHER.read_text()
    assert not re.search(r'^\s*exec\s+"\$ENTRY"', text, re.M)
    assert re.search(r'exec\s+"\$\w+"\s+-I\s+"\$ENTRY"', text)


def test_an_entry_point_symlinked_outside_the_install_is_refused(env, tmp_path):
    inst = install_stubs(env.root)
    outside = tmp_path / "outside.sh"
    outside.write_text('#!/bin/sh\necho escaped > "$PIN1_OUT/escaped.txt"\n')
    outside.chmod(0o755)
    replace_with_symlink(inst / "venv" / "bin" / "subagent-mcp", outside)
    r = run(env, env_override={"PIN1_OUT": str(env.out)})
    assert r.returncode == 78, (r.returncode, r.stderr)
    assert not (env.out / "escaped.txt").exists()
    assert not env.record.exists()
    assert r.stdout == ""


@pytest.mark.parametrize("part", ["venv", "bin"])
def test_a_symlinked_venv_or_bin_directory_is_refused(env, tmp_path, part):
    inst = install_stubs(env.root)
    target = inst / "venv" if part == "venv" else inst / "venv" / "bin"
    other = tmp_path / f"other-{part}"
    target.rename(other)
    os.symlink(other, target)
    r = run(env)
    assert r.returncode == 78, (part, r.returncode, r.stderr)
    assert not env.record.exists() and not entry_ran(env)


def test_an_entry_point_that_is_a_symlink_inside_the_install_is_refused_as_well(env):
    inst = install_stubs(env.root)
    real = inst / "venv" / "bin" / "real-entry"
    real.write_text("#!/bin/sh\nexit 0\n")
    real.chmod(0o755)
    replace_with_symlink(inst / "venv" / "bin" / "subagent-mcp", real)
    r = run(env)
    assert r.returncode == 78, (r.returncode, r.stderr)
    assert not env.record.exists()
