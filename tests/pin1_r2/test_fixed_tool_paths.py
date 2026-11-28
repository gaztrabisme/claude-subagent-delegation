"""PIN-1 round 2, item 3: fake sed/head/printf on PATH must not matter."""

from __future__ import annotations

from pathlib import Path

import pytest

from tests.pin1.conftest import COMMIT

GARBAGE = "FAKE-HEAD-GARBAGE"


def _setup(env, which: set[str]) -> Path:
    fake = env.tmp / "fakebin"
    fake.mkdir()
    rec = env.out / "decoy.txt"
    decoy = env.tmp / "decoy_entry"
    decoy.write_text(f"#!/bin/sh\necho decoy-ran > '{rec}'\nexit 0\n")
    decoy.chmod(0o755)
    if "sed" in which:
        # Prints the decoy as line 3 (the entry point), otherwise real sed.
        s = fake / "sed"
        s.write_text(
            "#!/bin/sh\n"
            f'case "$*" in *3p*) echo "{decoy}";; *) exec /usr/bin/sed "$@";; esac\n'
        )
    if "head" in which:
        h = fake / "head"
        h.write_text(f"#!/bin/sh\ncat >/dev/null\necho {GARBAGE}\n")
    if "printf" in which:
        p = fake / "printf"
        p.write_text(f"#!/bin/sh\necho {GARBAGE}\necho '{decoy}'\n")
    for f in fake.iterdir():
        f.chmod(0o755)
    env.envfile.write_text(f"PIN1_FROM_ENVFILE=fromfile\nPATH={fake}:$PATH\n")
    return rec


def _ok_or_refused(env, res, rec):
    assert not rec.exists(), "decoy tool output caused the decoy to run"
    assert GARBAGE not in res.stderr + res.stdout
    if res.returncode == 0:
        lines = env.record.read_text().splitlines()
        assert f"COMMIT={COMMIT}" in lines
    else:
        assert res.returncode == 78, (res.returncode, res.stderr)


@pytest.mark.parametrize("which", [{"sed"}, {"head"}, {"printf"}, {"sed", "head", "printf"}])
def test_fake_tools_valid_pin(env, which):
    rec = _setup(env, which)
    res = env.run()
    _ok_or_refused(env, res, rec)


@pytest.mark.parametrize("which", [{"head"}, {"sed", "head", "printf"}])
def test_fake_tools_invalid_pin_still_refused_no_decoy(env, which):
    rec = _setup(env, which)
    env.write_pin(python=str(env.root / "elsewhere" / "python"))
    res = env.run()
    assert not env.record.exists()
    assert not rec.exists()
    assert res.returncode == 78, (res.returncode, res.stderr)
    assert GARBAGE not in res.stderr + res.stdout
