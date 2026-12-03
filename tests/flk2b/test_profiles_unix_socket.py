"""FL4/FL5: every hook driver's sandbox profile reaches exactly one unix socket, the approval
socket, and keeps that socket's directory unwritable (FLK-2 threat model, compensating check).

The profile is the one the driver really spawns under (captured from `Process._start`, as
tests/r1a/test_a9 does), not a rebuilt one.
"""

from __future__ import annotations

import errno
import re
import subprocess
import sys

import pytest

from subagent import sandbox
from tests.r1a._helpers import sbpl_allows
from tests.r1a.test_a9_os_sandbox_drivers import (
    HOOK_DRIVERS,
    _capture_spawn_argv,
    _setup_providers,
)

UNIX_ALLOW = re.compile(r'\(allow network-outbound \(remote unix-socket \((literal|subpath) "((?:[^"\\]|\\.)*)"\)\)\)')


def _profile(tmp_path, monkeypatch, driver):
    monkeypatch.setattr(sandbox.sys, "platform", "darwin")
    ws, sock_dir, settings = _setup_providers(tmp_path, monkeypatch)
    argv = _capture_spawn_argv(monkeypatch, settings, ws, driver, f"fl4-{driver}")
    assert argv[:2] == ["/usr/bin/sandbox-exec", "-p"], argv[:3]
    return argv[2], ws, sock_dir, sock_dir / "approval.sock"


@pytest.mark.parametrize("driver", HOOK_DRIVERS)
def test_fl4_profile_allows_exactly_the_approval_socket_literal_and_denies_its_parent(
        tmp_path, monkeypatch, driver):
    """FL4a: for claude, codex, omp and dsh the profile has exactly one unix-socket allow (a literal for the approval socket); the socket's directory is write-denied (literal and subpath) and so is the socket file."""
    profile, _ws, sock_dir, sock = _profile(tmp_path, monkeypatch, driver)
    assert profile.count("unix-socket") == 1, profile.count("unix-socket")
    allows = UNIX_ALLOW.findall(profile)
    assert allows == [("literal", str(sock))], allows
    for target in (sock_dir, sock_dir / "other.sock", sock):
        assert not sbpl_allows(profile, "file-write*", target), target
    assert f'(deny file-write* (literal "{sock_dir}"))' in profile
    assert f'(deny file-write* (subpath "{sock_dir}"))' in profile


def test_fl4_antigravity_profile_allows_no_unix_socket_and_denies_the_socket_directory(
        tmp_path, monkeypatch):
    """FL4b: antigravity has no approval hook: its profile allows no unix socket at all, and the approval socket's directory and file are still write-denied."""
    profile, _ws, sock_dir, sock = _profile(tmp_path, monkeypatch, "antigravity")
    assert "unix-socket" not in profile
    for target in (sock_dir, sock_dir / "other.sock", sock):
        assert not sbpl_allows(profile, "file-write*", target), target


def _nests() -> bool:
    if sys.platform != "darwin":
        return False
    try:
        return subprocess.run([sandbox.SANDBOX_EXEC, "-p", "(version 1)(allow default)",
                               "/usr/bin/true"], capture_output=True).returncode == 0
    except OSError:
        return False


_PROBE = """
import errno, json, os, socket, sys
ws, sock_dir = sys.argv[1], sys.argv[2]
out = {}
os.chdir(ws); own = "own.sock"
s = socket.socket(socket.AF_UNIX); s.bind(own); s.listen(1)
out["bind_own"] = "ok"
try:
    c = socket.socket(socket.AF_UNIX); c.connect(own); out["connect_own"] = "connected"
except OSError as e:
    out["connect_own"] = e.errno
try:
    open(os.path.join(sock_dir, "intruder"), "w").close(); out["create_in_sock_dir"] = "created"
except OSError as e:
    out["create_in_sock_dir"] = e.errno
print(json.dumps(out))
"""


@pytest.mark.skipif(not _nests(), reason="Seatbelt cannot nest here (or not macOS)")
def test_fl5_under_the_real_profile_a_process_can_bind_but_not_connect_to_its_own_socket(
        tmp_path, monkeypatch):
    """FL5: under the claude driver's real generated profile a sandboxed process can bind its own unix socket in the workspace, cannot connect to it (EPERM), and cannot create a file in the approval socket's directory (EPERM)."""
    import json

    profile, ws, sock_dir, _sock = _profile(tmp_path, monkeypatch, "claude")
    proc = subprocess.run(
        [sandbox.SANDBOX_EXEC, "-p", profile, sys.executable, "-I", "-c", _PROBE, str(ws),
         str(sock_dir)], capture_output=True, text=True, timeout=30, cwd=str(ws))
    assert proc.returncode == 0, (proc.returncode, proc.stdout, proc.stderr)
    out = json.loads(proc.stdout.strip().splitlines()[-1])
    assert out["bind_own"] == "ok", out
    assert out["connect_own"] in (errno.EPERM, errno.EACCES), out
    assert out["create_in_sock_dir"] in (errno.EPERM, errno.EACCES), out
