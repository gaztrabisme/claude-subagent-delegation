"""PIN-1 r5: IFS and readonly in the env file cannot defeat the scrub."""

from __future__ import annotations

import pytest

from tests.pin1_r4.conftest import INSERT, run_observed
from tests.pin1_r5.conftest import ALL_TARGETS, SH_TARGETS, env, run_sh  # noqa: F401

VALUES = {"LD_PRELOAD": "/x/pre.so", "PYTHONPATH": "/x/pp", "__PYVENV_LAUNCHER__": "/x/l",
          "LD_LIBRARY_PATH": "/x/ld", "PYTHONHOME": "/x/home", "DYLD_INSERT_LIBRARIES": INSERT}
IFS_LINES = {"underscore": "IFS=_\n", "colon": "IFS=:\n", "space": "IFS=' '\n", "empty": "IFS=\n",
             "newline-and-underscore": "IFS='\n_'\n"}
REFUSED = "subagent-mcp launcher: refused:"


def _targets_text(names):
    return "".join(f"{n}={VALUES[n]}\n" for n in names)


def _is_refusal(proc):
    return (proc.returncode == 78 and proc.stdout == ""
            and any(line.startswith(REFUSED) for line in proc.stderr.splitlines()))


@pytest.mark.parametrize("ifs", sorted(IFS_LINES))
@pytest.mark.parametrize("position", ["before", "after"])
def test_ifs_in_env_file_does_not_defeat_scrub_sh_recorders(env, ifs, position):  # noqa: F811
    targets = _targets_text(SH_TARGETS)
    text = IFS_LINES[ifs] + targets if position == "before" else targets + IFS_LINES[ifs]
    proc, validator, pinned, entry = run_sh(env, envfile_text=text)
    if proc.returncode == 0:
        assert validator is not None and pinned is not None
        for name in SH_TARGETS:
            assert validator[name] == ["<unset>"], f"{name} reached the validator python"
            assert pinned[name] == ["<unset>"], f"{name} reached the pinned python"
    else:
        assert _is_refusal(proc), (proc.returncode, proc.stderr)
        assert pinned is None and not entry


@pytest.mark.parametrize("ifs", sorted(IFS_LINES))
def test_ifs_in_env_file_does_not_defeat_scrub_python_recorders(env, ifs):  # noqa: F811
    from tests.pin1_r4.conftest import install_stubs

    install_stubs(env.root)
    names = ["LD_PRELOAD", "DYLD_INSERT_LIBRARIES", "PYTHONPATH", "__PYVENV_LAUNCHER__"]
    fileset = dict(zip(names, (VALUES[n] for n in names), strict=True))
    # run_observed writes `NAME=value` lines; put IFS first by embedding it in the first name's slot
    proc, validator, pinned = run_observed(env, envfile={"IFS": IFS_LINES[ifs].split("=", 1)[1].strip("\n") or "",
                                                         **fileset})
    if proc.returncode == 0:
        assert validator is not None and pinned is not None
        for name in ("LD_PRELOAD", "DYLD_INSERT_LIBRARIES", "PYTHONPATH"):
            assert name not in validator and name not in pinned["env"], name
    else:
        assert _is_refusal(proc), (proc.returncode, proc.stderr)
        assert pinned is None


READONLY_FORMS = {
    "readonly-assign": "readonly {n}=/x\n",
    "export-then-readonly": "export {n}=/x\nreadonly {n}\n",
    "assign-readonly-separate": "{n}=/x\nreadonly {n}\n",
}


@pytest.mark.parametrize("name", ["DYLD_INSERT_LIBRARIES", "LD_PRELOAD", "PYTHONPATH", "__PYVENV_LAUNCHER__"])
@pytest.mark.parametrize("form", sorted(READONLY_FORMS))
def test_readonly_target_makes_the_launcher_refuse(env, name, form):  # noqa: F811
    text = READONLY_FORMS[form].format(n=name)
    proc, validator, pinned, entry = run_sh(env, envfile_text=text)
    assert proc.returncode != 0, "launcher exited 0 with a readonly target present"
    assert _is_refusal(proc), (proc.returncode, proc.stdout, proc.stderr)
    assert validator is None, "validator python ran"
    assert pinned is None, "pinned python ran"
    assert not entry, "entry point ran"


def test_regression_normal_env_file_and_caller_targets_still_succeed(env):  # noqa: F811
    caller = {"LD_PRELOAD": "/c/pre.so", "PYTHONPATH": "/c/pp", "__PYVENV_LAUNCHER__": "/c/l"}
    args = ["--", "a b", "$HOME", "*"]
    proc, validator, pinned, entry = run_sh(env, *args, caller=dict(caller))
    assert proc.returncode == 0, proc.stderr
    assert proc.stdout == ""
    assert pinned["ARG"][0] == "-I"
    assert pinned["ARG"][-4:] == args
    assert pinned["COMMIT"] == [env.commit]
    for name in SH_TARGETS:
        assert validator[name] == ["<unset>"], name
        assert pinned[name] == ["<unset>"], name


def test_regression_env_file_values_still_pass_and_python_recorders_agree(env):  # noqa: F811
    from tests.pin1_r4.conftest import install_stubs

    install_stubs(env.root)
    proc, validator, pinned = run_observed(env, caller={"PYTHONPATH": "/c/pp", "LD_PRELOAD": "/c/p.so"},
                                           envfile={"MY_PYTHON_FLAG": "keep"})
    assert proc.returncode == 0, proc.stderr
    assert pinned["env"]["MY_PYTHON_FLAG"] == "keep"
    assert pinned["env"]["PIN1_FROM_ENVFILE"] == "fromfile"
    assert "PYTHONPATH" not in pinned["env"] and "LD_PRELOAD" not in pinned["env"]
    assert "PYTHONPATH" not in validator
