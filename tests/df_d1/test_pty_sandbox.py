"""D1: antigravity workers need a pty; the Seatbelt profile must allow pty devices, narrowly."""
from __future__ import annotations

import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

from subagent import sandbox

LIVE = sys.platform == "darwin" and os.path.exists("/usr/bin/sandbox-exec")
live = pytest.mark.skipif(not LIVE, reason="needs macOS sandbox-exec")

FORBIDDEN = ["/dev/disk", "/dev/rdisk", "/dev/mem", "/dev/kmem", "/dev/pf", "/dev/bpf",
             "/dev/pty", "/dev/tty*", "/dev/tty[", "/dev/random", "/dev/urandom"]


def _profile(tmp_path: Path, devices: bool) -> str:
    return sandbox.build_profile([], [str(tmp_path)], write_allow_devices=devices)


def _dev_rules(profile: str) -> list[str]:
    return [ln for ln in profile.splitlines() if "/dev" in ln]


def test_true_profile_allows_ptmx(tmp_path):
    profile = _profile(tmp_path, True)
    assert re.search(r'\(literal "/dev/ptmx"\)', profile)


def test_true_profile_allows_ttys_digits_regex(tmp_path):
    profile = _profile(tmp_path, True)
    assert re.search(r'\(regex #"\^/dev/ttys\[0-9\]\+\$"\)', profile)


def test_pty_rules_grant_ioctl_and_read_write(tmp_path):
    profile = _profile(tmp_path, True)
    for needle in ('"/dev/ptmx"', "/dev/ttys"):
        rules = [ln for ln in profile.splitlines() if needle in ln]
        assert rules, needle
        ops = " ".join(rules)
        assert "file-ioctl" in ops, needle
        assert "file-write*" in ops, needle
        assert "file-read*" in ops, needle


def test_true_profile_is_narrow(tmp_path):
    profile = _profile(tmp_path, True)
    assert '(subpath "/dev")' not in profile
    assert '(subpath "/dev/")' not in profile
    for bad in FORBIDDEN:
        assert bad not in profile, bad
    # The only /dev regex is the ttys<digits> one.
    for ln in _dev_rules(profile):
        for rx in re.findall(r'\(regex #"([^"]*)"\)', ln):
            assert rx == "^/dev/ttys[0-9]+$", rx
    # Any /dev subpath is still just /dev/fd.
    for sub in re.findall(r'\(subpath "(/dev[^"]*)"\)', profile):
        assert sub == "/dev/fd", sub


def test_false_profile_has_no_pty_rules(tmp_path):
    profile = _profile(tmp_path, False)
    assert "ptmx" not in profile
    assert "ttys" not in profile
    assert "file-ioctl" not in profile
    assert "/dev" not in profile


def test_devices_flag_needs_write_allow():
    profile = sandbox.build_profile([], None, write_allow_devices=True)
    assert "ptmx" not in profile and "ttys" not in profile


def test_agent_profile_kwargs_sets_devices_true(tmp_path):
    kw = sandbox.agent_profile_kwargs(
        session_root=tmp_path / "s", agent_id="a1",
        approval_socket=str(tmp_path / "s" / "sock"), base_url=None,
        write_roots=[str(tmp_path)],
    )
    assert kw["write_allow_devices"] is True
    profile = sandbox.build_profile([], kw["write_allow"], write_allow_devices=kw["write_allow_devices"])
    assert "/dev/ptmx" in profile


def _run(tmp_path: Path, code: str, devices: bool) -> subprocess.CompletedProcess:
    ws = tmp_path / "ws"
    ws.mkdir(exist_ok=True)
    argv = sandbox.wrap_argv([sys.executable, "-c", code], [str(tmp_path / "denied")],
                             [str(ws)], write_allow_devices=devices)
    return subprocess.run(argv, capture_output=True, text=True, timeout=60, cwd=ws)


PTY_CODE = (
    "import os, pty\n"
    "m, s = pty.openpty()\n"
    "os.write(s, b'hi\\n')\n"
    "data = os.read(m, 100)\n"
    "assert b'hi' in data, data\n"
)


@live
def test_live_openpty_works_with_devices(tmp_path):
    r = _run(tmp_path, PTY_CODE, True)
    assert r.returncode == 0, r.stderr


@live
def test_live_openpty_fails_without_devices(tmp_path):
    r = _run(tmp_path, PTY_CODE, False)
    assert r.returncode != 0


@live
def test_live_non_pty_device_write_still_refused(tmp_path):
    code = ("import os, sys\n"
            "try:\n    os.open('/dev/urandom', os.O_WRONLY)\n"
            "except PermissionError:\n    sys.exit(0)\n"
            "sys.exit(7)\n")
    r = _run(tmp_path, code, True)
    assert r.returncode == 0, (r.returncode, r.stderr)


@live
def test_live_write_outside_root_still_refused(tmp_path):
    outside = tmp_path / "outside.txt"
    code = (f"import sys\ntry:\n    open({str(outside)!r}, 'w').write('x')\n"
            "except PermissionError:\n    sys.exit(0)\nsys.exit(7)\n")
    r = _run(tmp_path, code, True)
    assert r.returncode == 0, (r.returncode, r.stderr)
    assert not outside.exists()
