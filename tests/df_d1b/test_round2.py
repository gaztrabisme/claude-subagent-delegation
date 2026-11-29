"""D1 round 2: pty grants are paired with a deny for drivers that must not hold ptys."""
from __future__ import annotations

import inspect
import os
import subprocess
import sys
from pathlib import Path

import pytest

from subagent import sandbox, verify
from tests.conftest import make_settings

LIVE = sys.platform == "darwin" and os.path.exists("/usr/bin/sandbox-exec")
live = pytest.mark.skipif(not LIVE, reason="needs macOS sandbox-exec")

DENY_PTY = ('(deny file-read* file-write* file-ioctl (literal "/dev/ptmx") '
            '(regex #"^/dev/ttys[0-9]+$"))')
TIOCSTI = "(deny file-ioctl (ioctl-command #x80017472))"


def _profile(tmp_path: Path, **kw) -> str:
    return sandbox.build_profile([], [str(tmp_path)], write_allow_devices=True, **kw)


def _lines(profile: str) -> list[str]:
    return [ln.strip() for ln in profile.splitlines()]


def test_deny_pty_rule_is_last_and_after_the_allow(tmp_path):
    lines = _lines(_profile(tmp_path, deny_pty=True))
    assert DENY_PTY in lines
    allow_idx = max(i for i, ln in enumerate(lines)
                    if ln.startswith("(allow") and "/dev/ptmx" in ln)
    assert lines.index(DENY_PTY) > allow_idx
    last_allow = max(i for i, ln in enumerate(lines) if ln.startswith("(allow"))
    assert lines.index(DENY_PTY) > last_allow


def test_no_deny_pty_rule_by_default(tmp_path):
    for profile in (_profile(tmp_path),
                    sandbox.build_profile([], [str(tmp_path)])):
        assert DENY_PTY not in _lines(profile)
        assert not any(ln.startswith("(deny") and "/dev/ptmx" in ln
                       for ln in _lines(profile))


def test_wrap_argv_accepts_deny_pty(tmp_path):
    assert "deny_pty" in inspect.signature(sandbox.wrap_argv).parameters
    assert "deny_pty" in inspect.signature(sandbox.build_profile).parameters
    argv = sandbox.wrap_argv(["true"], [str(tmp_path / "x")], [str(tmp_path)],
                             write_allow_devices=True, deny_pty=True)
    assert DENY_PTY in argv[2].splitlines() or DENY_PTY in _lines(argv[2])


def test_tiocsti_deny_present_with_devices(tmp_path):
    assert TIOCSTI in _lines(_profile(tmp_path))
    assert TIOCSTI in _lines(_profile(tmp_path, deny_pty=True))


def _kwargs(driver: str, tmp_path: Path) -> dict:
    return sandbox.agent_profile_kwargs(
        session_root=tmp_path / "s", agent_id="a1", approval_socket=str(tmp_path / "s" / "ap.sock"),
        base_url=None, write_roots=[str(tmp_path)], driver=driver,
    )


@pytest.mark.parametrize("driver", ["claude", "codex", "dsh", "omp"])
def test_agent_kwargs_deny_pty_for_ordinary_drivers(driver, tmp_path):
    assert _kwargs(driver, tmp_path).get("deny_pty") is True


def test_agent_kwargs_antigravity_keeps_pty(tmp_path):
    kw = _kwargs("antigravity", tmp_path)
    assert kw["write_allow_devices"] is True
    assert kw.get("deny_pty") is not True


@pytest.mark.skipif(sys.platform != "darwin", reason="verification sandbox is macOS only")
def test_verification_profile_denies_ptys(tmp_path, monkeypatch):
    seen: dict = {}

    def fake_wrap(argv, paths, *a, **kw):
        seen.update(kw)
        return argv

    monkeypatch.setattr(verify.sandbox, "wrap_argv", fake_wrap)
    verify.run_verification("true", tmp_path, make_settings(tmp_path))
    assert seen.get("write_allow_devices") is True
    assert seen.get("deny_pty") is True


_PROBE = r"""
import pty, fcntl, sys
try:
    pty.openpty()
except OSError:
    print("NOPTY"); sys.exit(0)
m, s = pty.openpty()
try:
    fcntl.ioctl(s, 0x80017472, b"x"); print("STI-OK")
except OSError:
    print("PTY-STI-FAIL")
"""


def _run(profile: str) -> str:
    return subprocess.run(["/usr/bin/sandbox-exec", "-p", profile, sys.executable, "-c", _PROBE],
                          capture_output=True, text=True, timeout=60).stdout.strip()


@live
def test_live_deny_pty_blocks_openpty(tmp_path):
    assert _run(_profile(tmp_path, deny_pty=True)) == "NOPTY"


@live
def test_live_devices_without_deny_pty_allows_pty_but_not_tiocsti(tmp_path):
    # macOS also refuses TIOCSTI unsandboxed, so this pins the outcome, not the rule's effect.
    assert _run(_profile(tmp_path)) == "PTY-STI-FAIL"
