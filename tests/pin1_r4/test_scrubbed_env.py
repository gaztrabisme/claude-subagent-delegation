"""PIN-1 r4: loader, PYTHON* and __PYVENV_LAUNCHER__ variables never reach the validator or the pinned python."""

from __future__ import annotations

import os

import pytest

from tests.pin1_r4.conftest import HOSTILE, KEPT, env, install_stubs, run_observed  # noqa: F401


@pytest.fixture(autouse=True)
def _stubs(env):  # noqa: F811
    install_stubs(env.root)


def _assert_clean(proc, validator, pinned, names):
    assert proc.returncode == 0, proc.stderr
    assert validator is not None, "validator python never ran"
    assert pinned is not None, "pinned python never ran"
    for name in names:
        assert name not in validator, f"{name} reached the validator python"
        assert name not in pinned["env"], f"{name} reached the pinned python"


@pytest.mark.parametrize("name", sorted(HOSTILE))
def test_variable_from_env_file_is_removed(env, name):  # noqa: F811
    proc, validator, pinned = run_observed(env, envfile={name: HOSTILE[name]})
    _assert_clean(proc, validator, pinned, [name])


@pytest.mark.parametrize("name", sorted(HOSTILE))
def test_variable_from_caller_is_removed(env, name):  # noqa: F811
    proc, validator, pinned = run_observed(env, caller={name: HOSTILE[name]})
    _assert_clean(proc, validator, pinned, [name])


def test_all_variables_from_both_sources_together(env):  # noqa: F811
    names = sorted(HOSTILE)
    half = len(names) // 2
    caller = {n: HOSTILE[n] for n in names[:half]}
    envfile = {n: HOSTILE[n] for n in names[half:]}
    proc, validator, pinned = run_observed(env, caller=caller, envfile=envfile)
    _assert_clean(proc, validator, pinned, names)
    both = run_observed(env, caller=dict(HOSTILE), envfile=dict(HOSTILE))
    _assert_clean(*both, names)


def test_no_python_or_loader_name_survives_by_prefix(env):  # noqa: F811
    envfile = dict(HOSTILE) | {"PYTHONFAULTHANDLER": "1", "PYTHONUTF8": "1", "LD_DEBUG": "all",
                               "DYLD_PRINT_LIBRARIES": "1", "DYLD_IMAGE_SUFFIX": "_evil"}
    proc, validator, pinned = run_observed(env, envfile=envfile)
    assert proc.returncode == 0, proc.stderr
    for seen in (validator, pinned["env"]):
        bad = [k for k in seen if k.startswith(("PYTHON", "DYLD_", "LD_")) or k == "__PYVENV_LAUNCHER__"]
        assert bad == []


def test_other_env_file_values_and_lookalike_names_pass_through(env):  # noqa: F811
    proc, validator, pinned = run_observed(env, envfile=dict(HOSTILE) | KEPT)
    assert proc.returncode == 0, proc.stderr
    assert pinned["env"]["PIN1_FROM_ENVFILE"] == "fromfile"
    for key, value in KEPT.items():
        assert pinned["env"].get(key) == value
        assert validator.get(key) == value


def test_control_plain_env_file_and_lookalike_names_pass_through(env):  # noqa: F811
    proc, validator, pinned = run_observed(env, envfile=dict(KEPT))
    assert proc.returncode == 0, proc.stderr
    assert pinned["env"]["PIN1_FROM_ENVFILE"] == "fromfile"
    for key, value in KEPT.items():
        assert pinned["env"].get(key) == value
        assert validator.get(key) == value


def test_arguments_and_commit_marker_still_reach_the_pinned_python(env):  # noqa: F811
    proc, _, pinned = run_observed(env, "--", "a b", "$HOME", envfile=dict(HOSTILE))
    assert proc.returncode == 0, proc.stderr
    argv = pinned["argv"]
    assert argv[1] == "-I"
    assert argv[2] == str(env.root / "installs" / env.commit / "venv" / "bin" / "subagent-mcp")
    assert argv[3:] == ["--", "a b", "$HOME"]
    assert pinned["env"]["SUBAGENT_SERVED_COMMIT"] == env.commit


def test_pinned_python_is_exec_ed_by_its_canonical_path(env):  # noqa: F811
    real = env.root / "installs" / env.commit
    link = env.tmp / "alias"
    os.symlink(real, link)
    env.write_pin(install_path=str(link), python=str(link / "venv" / "bin" / "python"))
    proc, _, pinned = run_observed(env)
    assert proc.returncode == 0, proc.stderr
    assert pinned["argv"][0] == str(real / "venv" / "bin" / "python")
    assert pinned["argv"][2] == str(real / "venv" / "bin" / "subagent-mcp")


def test_refusal_still_exits_78_with_hostile_env(env):  # noqa: F811
    env.served.write_text("{not json")
    proc, validator, pinned = run_observed(env, envfile=dict(HOSTILE))
    assert proc.returncode == 78
    assert proc.stdout == ""
    assert pinned is None
    assert validator is not None
    assert not [k for k in validator if k.startswith(("PYTHON", "DYLD_", "LD_")) or k == "__PYVENV_LAUNCHER__"]


def test_nothing_is_written_outside_the_test_folder(env):  # noqa: F811
    before = sorted(p.name for p in env.home.iterdir())
    run_observed(env, envfile=dict(HOSTILE))
    assert sorted(p.name for p in env.home.iterdir()) == before
