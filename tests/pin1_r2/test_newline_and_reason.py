"""PIN-1 round 2, items 1 and 2 (see SPEC.md)."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

from tests.pin1.conftest import COMMIT, LAUNCHER, make_install, pin_for

PREFIX = "subagent-mcp launcher: refused:"


def decoy_script(record: Path) -> str:
    return f"#!/bin/sh\necho decoy-ran > '{record}'\nexit 0\n"


def assert_refused_with_reason(res, env=None):
    assert res.returncode == 78, (res.returncode, res.stdout, res.stderr)
    assert res.stdout == ""
    lines = [ln for ln in res.stderr.splitlines() if ln.startswith(PREFIX)]
    assert len(lines) == 1, res.stderr
    assert lines[0][len(PREFIX):].strip() != "", f"empty reason: {lines[0]!r}"


def _newline_root(env, sep: str) -> Path:
    root = env.tmp / f"nl{sep}b"
    root.mkdir()
    env.root = root
    make_install(root, COMMIT)
    (root / "served.json").write_text(json.dumps(pin_for(root, COMMIT)))
    return root


@pytest.mark.parametrize("sep", ["\n", "\r"])
def test_session_root_with_newline_or_cr_refused_decoy_not_run(env, sep):
    decoy = env.tmp / "nl"
    rec = env.out / "decoy.txt"
    decoy.write_text(decoy_script(rec))
    decoy.chmod(0o755)
    _newline_root(env, sep)
    res = env.run()
    assert not rec.exists(), "decoy executable was run"
    assert not env.record.exists(), "pin stub ran under a newline root"
    assert_refused_with_reason(res)


@pytest.mark.parametrize("sep", ["\n", "\r"])
def test_install_path_with_newline_or_cr_refused(env, sep):
    env.write_pin(install_path=str(env.root / "installs" / COMMIT) + sep + "x")
    res = env.run()
    assert not env.record.exists()
    assert_refused_with_reason(res)


def test_install_path_symlinked_dir_with_newline_name_refused(env):
    # installs/<commit> is a real dir; the pin names a newline-containing
    # symlink to it. It must refuse, never exec through that path.
    link = env.root / "installs" / f"{COMMIT}\nx"
    link.symlink_to(env.root / "installs" / COMMIT)
    env.write_pin(install_path=str(link))
    res = env.run()
    assert not env.record.exists()
    assert_refused_with_reason(res)


def _fake_python(tmp: Path) -> Path:
    p = tmp / "fakebin" / "python3"
    p.parent.mkdir(exist_ok=True)
    p.write_text("#!/bin/sh\nexit 1\n")
    p.chmod(0o755)
    return p


def test_silent_failing_validator_gives_nonempty_reason(env):
    """Validator python exits 1 with no output.

    /usr/bin/python3 cannot be hidden without root, so the launcher text is
    copied with that path pointed at the fake; the reason handling is
    what is under test.
    """
    text = LAUNCHER.read_text()
    assert "/usr/bin/python3" in text, "launcher no longer names /usr/bin/python3"
    fake = _fake_python(env.tmp)
    copy = env.tmp / "launcher_copy.sh"
    copy.write_text(text.replace("/usr/bin/python3", str(fake)))
    run_env = {
        "PATH": f"{fake.parent}:/usr/bin:/bin",
        "HOME": str(env.home),
        "SUBAGENT_SESSION_ROOT": str(env.root),
        "PIN1_RECORD": str(env.record),
    }
    res = subprocess.run(["sh", str(copy)], env=run_env, capture_output=True,
                         text=True, cwd=str(env.tmp), timeout=30)
    assert not env.record.exists()
    assert_refused_with_reason(res)


@pytest.mark.skipif(os.access("/usr/bin/python3", os.X_OK),
                    reason="cannot hide /usr/bin/python3 without root; "
                           "the fallback branch is unreachable here")
def test_path_fallback_fake_python_gives_nonempty_reason(env):
    fake = _fake_python(env.tmp)
    res = env.run(env_override={"PATH": f"{fake.parent}:{os.environ.get('PATH', '')}"})
    assert_refused_with_reason(res)
