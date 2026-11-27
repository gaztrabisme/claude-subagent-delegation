"""FLK-2 fix tests (Fable B1, B2, N4): the runs directory is pinned, the lock path is not
trusted, and the lock is released on any error.

Guards (green on head) are named FM*G. Everything else must fail on head.

Fixed interfaces the builder must provide:
  * FM1d: every Seatbelt driver's profile carries an explicit
    `(deny file-write* (subpath "<session_root>/runs"))` (defence in depth: it must hold even
    in a layout where a write root would otherwise cover the session root).
  * FM2: `Supervisor.serve` opens `.claim` and `supervisor.lock` without following links
    (O_NOFOLLOW) and without blocking (O_NONBLOCK), checks a regular file owned by this uid,
    caps the read, and checks the run directory is a real directory owned by this uid. Any
    violation raises an Exception and logs a WARNING on "sam" that names the run id. It never
    blocks, never follows a link, and never reads more than a small cap (tracemalloc peak
    under 8 MB for a 64 MB lock file). A small regular own-uid non-JSON lock stays "stale":
    replaced, as today.
  * FM3: any exception between claim and bind, or after bind (chmod), releases the lock; a
    retry in the same process, even on the same Supervisor, succeeds.
"""

from __future__ import annotations

import dataclasses
import errno
import json
import logging
import os
import subprocess
import sys
import tempfile
import threading
import tracemalloc
from pathlib import Path

import anyio
import pytest

from subagent import sandbox
from subagent.guard import supervisor as supervisor_mod
from subagent.guard.supervisor import Supervisor
from tests.conftest import make_settings
from tests.r1a._helpers import sbpl_allows
from tests.r1a.test_a9_os_sandbox_drivers import _capture_spawn_argv, _setup_providers

DRIVERS = ("claude", "codex", "omp", "dsh", "antigravity")
RUN = "run-flk2c"
DEADLINE = 6.0


def _short() -> Path:
    return Path(tempfile.mkdtemp(prefix="flk2c-", dir="/tmp"))


def _settings(tmp_path, sock, run_id=RUN, session_root=None):
    base = make_settings(tmp_path)
    return dataclasses.replace(base, session_root=session_root or tmp_path / "sessions",
                               approval_socket=str(sock), run_id=run_id)


def _run_dir(settings) -> Path:
    return Path(settings.session_root) / "runs" / settings.run_id


@pytest.fixture
def sam():
    records: list[logging.LogRecord] = []

    class H(logging.Handler):
        def emit(self, record):
            records.append(record)

    log = logging.getLogger("sam")
    handler, level = H(level=logging.DEBUG), log.level
    log.addHandler(handler)
    log.setLevel(logging.DEBUG)
    yield records
    log.removeHandler(handler)
    log.setLevel(level)


def _attempt(sup: Supervisor, hold: float = 0.3):
    """Serve once in a thread. Returns (finished_in_time, error or None)."""
    box: list = []

    def go():
        async def main():
            async with anyio.create_task_group() as tg:
                await tg.start(sup.serve)
                await anyio.sleep(hold)
                tg.cancel_scope.cancel()

        try:
            anyio.run(main)
            box.append(None)
        except BaseException as exc:  # noqa: BLE001
            box.append(exc)

    t = threading.Thread(target=go, daemon=True)
    t.start()
    t.join(DEADLINE)
    return (not t.is_alive()), (box[0] if box else None)


def _refused_with_reason(finished, err, records, run_id=RUN):
    assert finished, "serve blocked"
    assert err is not None, "serve was not refused"
    assert [r for r in records if r.levelno >= logging.WARNING and run_id in r.getMessage()], [
        r.getMessage() for r in records]


# ---- FM1: the runs directory is out of a worker's reach -------------------------------------

def _profile(tmp_path, monkeypatch, driver):
    monkeypatch.setattr(sandbox.sys, "platform", "darwin")
    ws, sock_dir, settings = _setup_providers(tmp_path, monkeypatch)
    argv = _capture_spawn_argv(monkeypatch, settings, ws, driver, f"fm1-{driver}")
    assert argv[:2] == ["/usr/bin/sandbox-exec", "-p"], argv[:3]
    return argv[2], ws, settings


@pytest.mark.parametrize("driver", DRIVERS)
def test_fm1g_profile_denies_every_write_under_runs(tmp_path, monkeypatch, driver):
    """FM1G (guard): under each driver's real profile nothing under <session_root>/runs can be created, deleted, truncated or renamed (all file-write*)."""
    profile, _ws, settings = _profile(tmp_path, monkeypatch, driver)
    runs = settings.session_root / "runs"
    for target in (runs, runs / "r1", runs / "r1" / "supervisor.lock", runs / "r1" / ".claim",
                   runs / "new-run" / "supervisor.lock"):
        assert not sbpl_allows(profile, "file-write*", target), target


@pytest.mark.parametrize("driver", DRIVERS)
def test_fm1d_profile_has_an_explicit_runs_deny(tmp_path, monkeypatch, driver):
    """FM1d: each driver's profile carries an explicit deny file-write* subpath rule for <session_root>/runs."""
    profile, _ws, settings = _profile(tmp_path, monkeypatch, driver)
    runs = (settings.session_root / "runs").resolve()
    assert f'(deny file-write* (subpath "{runs}"))' in profile


def test_fm1g_config_refuses_a_workspace_that_contains_the_session_root(tmp_path, monkeypatch):
    """FM1G (guard): the layout where a write root (the workspace) contains the session root is refused by config, so it cannot arise."""
    _ws, _sock, settings = _setup_providers(tmp_path, monkeypatch)
    inside = dataclasses.replace(settings, session_root=tmp_path / "ws" / "sessions")
    assert inside.workspace_refusal(tmp_path / "ws") is not None


def _nests() -> bool:
    if sys.platform != "darwin":
        return False
    try:
        return subprocess.run([sandbox.SANDBOX_EXEC, "-p", "(version 1)(allow default)",
                               "/usr/bin/true"], capture_output=True).returncode == 0
    except OSError:
        return False


_PROBE = """
import json, os, sys
runs = sys.argv[1]
out = {}
def t(name, fn):
    try:
        fn(); out[name] = "ALLOWED"
    except OSError as e:
        out[name] = e.errno
lock = os.path.join(runs, "r1", "supervisor.lock")
t("create", lambda: open(os.path.join(runs, "r1", "x"), "w").close())
t("mkdir", lambda: os.mkdir(os.path.join(runs, "r2")))
t("truncate", lambda: open(lock, "w").close())
t("delete", lambda: os.remove(lock))
t("rename", lambda: os.rename(lock, lock + ".moved"))
print(json.dumps(out))
"""


@pytest.mark.skipif(not _nests(), reason="Seatbelt cannot nest here (or not macOS)")
def test_fm1g_darwin_probe_cannot_touch_the_runs_directory(tmp_path, monkeypatch):
    """FM1G (guard, darwin): under the claude driver's real profile a process cannot create, mkdir, truncate, delete or rename inside <session_root>/runs (all EPERM)."""
    profile, ws, settings = _profile(tmp_path, monkeypatch, "claude")
    runs = settings.session_root / "runs"
    (runs / "r1").mkdir(parents=True)
    lock = runs / "r1" / "supervisor.lock"
    lock.write_text(json.dumps({"pid": os.getpid(), "socket": "/s"}))
    proc = subprocess.run([sandbox.SANDBOX_EXEC, "-p", profile, sys.executable, "-I", "-c", _PROBE,
                           str(runs)], capture_output=True, text=True, timeout=30, cwd=str(ws))
    assert proc.returncode == 0, (proc.stdout, proc.stderr)
    out = json.loads(proc.stdout.strip().splitlines()[-1])
    assert all(v in (errno.EPERM, errno.EACCES) for v in out.values()), out
    assert lock.read_text().startswith("{")


# ---- FM2: the lock path is attacked ---------------------------------------------------------

def _prep(tmp_path):
    sock = _short() / "a.sock"
    s = _settings(tmp_path, sock)
    _run_dir(s).mkdir(parents=True)
    return s, sock


def test_fm2_symlink_at_claim_is_refused_and_not_followed(tmp_path, sam):
    """FM2a: `.claim` is a symlink: serve refuses with a logged reason and never creates the link's target."""
    s, _ = _prep(tmp_path)
    victim = tmp_path / "victim"
    (_run_dir(s) / ".claim").symlink_to(victim)
    finished, err = _attempt(Supervisor(s))
    _refused_with_reason(finished, err, sam)
    assert not victim.exists()


def test_fm2_fifo_at_claim_is_refused_without_blocking(tmp_path, sam):
    """FM2b: `.claim` is a FIFO: serve refuses with a logged reason within the deadline instead of blocking in open()."""
    s, _ = _prep(tmp_path)
    fifo = _run_dir(s) / ".claim"
    os.mkfifo(fifo)
    try:
        finished, err = _attempt(Supervisor(s))
    finally:
        with __import__("contextlib").suppress(OSError):  # release a blocked writer, if any
            os.close(os.open(fifo, os.O_RDONLY | os.O_NONBLOCK))
    _refused_with_reason(finished, err, sam)


def test_fm2_dangling_symlink_at_lock_is_refused_not_replaced(tmp_path, sam):
    """FM2c: `supervisor.lock` is a dangling symlink: serve refuses with a logged reason, and the link is not followed."""
    s, _ = _prep(tmp_path)
    target = tmp_path / "elsewhere"
    (_run_dir(s) / "supervisor.lock").symlink_to(target)
    finished, err = _attempt(Supervisor(s))
    _refused_with_reason(finished, err, sam)
    assert not target.exists()


def test_fm2_symlink_to_a_huge_file_at_lock_is_refused_without_reading(tmp_path, sam):
    """FM2d: `supervisor.lock` is a symlink to a 64 MB file (stands in for /dev/zero, which would be unbounded): serve refuses and never reads through the link."""
    s, _ = _prep(tmp_path)
    huge = tmp_path / "huge"
    with open(huge, "wb") as fh:
        fh.truncate(64 * 1024 * 1024)
    (_run_dir(s) / "supervisor.lock").symlink_to(huge)
    tracemalloc.start()
    try:
        finished, err = _attempt(Supervisor(s))
        peak = tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()
    _refused_with_reason(finished, err, sam)
    assert peak < 8_000_000, peak


def test_fm2_fifo_at_lock_is_refused_without_blocking(tmp_path, sam):
    """FM2e: `supervisor.lock` is a FIFO: serve refuses with a logged reason within the deadline instead of blocking in a read."""
    s, _ = _prep(tmp_path)
    fifo = _run_dir(s) / "supervisor.lock"
    os.mkfifo(fifo)
    try:
        finished, err = _attempt(Supervisor(s))
    finally:
        with __import__("contextlib").suppress(OSError):
            fd = os.open(fifo, os.O_WRONLY | os.O_NONBLOCK)
            os.close(fd)
    _refused_with_reason(finished, err, sam)


def test_fm2_directory_at_lock_is_refused_with_a_logged_reason(tmp_path, sam):
    """FM2f: `supervisor.lock` is a directory: serve refuses with a logged reason naming the run (not a bare unlink error)."""
    s, _ = _prep(tmp_path)
    (_run_dir(s) / "supervisor.lock").mkdir()
    finished, err = _attempt(Supervisor(s))
    _refused_with_reason(finished, err, sam)


def test_fm2_run_directory_that_is_a_symlink_is_refused(tmp_path, sam):
    """FM2g: `runs/<run_id>` is a symlink to another directory: serve refuses with a logged reason and creates nothing there."""
    sock = _short() / "a.sock"
    s = _settings(tmp_path, sock)
    other = tmp_path / "other-dir"
    other.mkdir()
    (Path(s.session_root) / "runs").mkdir(parents=True)
    _run_dir(s).symlink_to(other)
    finished, err = _attempt(Supervisor(s))
    _refused_with_reason(finished, err, sam)
    assert list(other.iterdir()) == []


def test_fm2_oversized_lock_is_refused_with_a_capped_read(tmp_path, sam):
    """FM2h: a 64 MB lock file is refused with a logged reason and read only up to a small cap (tracemalloc peak under 8 MB)."""
    s, _ = _prep(tmp_path)
    big = _run_dir(s) / "supervisor.lock"
    with open(big, "wb") as fh:
        fh.truncate(64 * 1024 * 1024)
    tracemalloc.start()
    try:
        finished, err = _attempt(Supervisor(s))
        peak = tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()
    _refused_with_reason(finished, err, sam)
    assert peak < 8_000_000, peak


def test_fm2g_small_garbage_lock_is_stale_and_replaced_as_today(tmp_path):
    """FM2G (guard): a small regular own-uid lock that is not JSON is stale: serve replaces it and serves."""
    s, sock = _prep(tmp_path)
    (_run_dir(s) / "supervisor.lock").write_text("not json at all")
    finished, err = _attempt(Supervisor(s))
    assert finished and err is None, err
    del sock


def test_fm2g_live_lock_for_the_same_run_is_refused_and_for_another_run_is_ignored(tmp_path, sam):
    """FM2G (guard): a planted live-pid lock for this run refuses (as today); one for another run does not matter."""
    s, _ = _prep(tmp_path)
    other_dir = Path(s.session_root) / "runs" / "some-other-run"
    other_dir.mkdir(parents=True)
    (other_dir / "supervisor.lock").write_text(json.dumps({"pid": os.getpid(), "socket": "/x"}))
    finished, err = _attempt(Supervisor(s))
    assert finished and err is None, err
    (_run_dir(s) / "supervisor.lock").write_text(json.dumps({"pid": os.getpid(), "socket": "/y"}))
    finished, err = _attempt(Supervisor(s))
    _refused_with_reason(finished, err, sam)


# ---- FM3: release on any error ---------------------------------------------------------------

def test_fm3_error_between_claim_and_bind_releases_the_lock_and_a_retry_succeeds(tmp_path):
    """FM3a: a non-socket file at the socket path makes serve raise after the claim; the lock is released, and after the file is removed the same Supervisor serves."""
    sock = _short() / "a.sock"
    s = _settings(tmp_path, sock)
    sock.write_text("not a socket")
    sup = Supervisor(s)
    finished, err = _attempt(sup)
    assert finished and err is not None
    assert not (_run_dir(s) / "supervisor.lock").exists(), "the lock leaked"
    sock.unlink()
    finished, err = _attempt(sup)
    assert finished and err is None, err
    sup.cleanup()


def test_fm3_error_after_bind_releases_the_lock_and_a_retry_succeeds(tmp_path, monkeypatch):
    """FM3b: chmod raising after the bind releases the lock; a retry on the same Supervisor, with chmod restored, serves."""
    sock = _short() / "a.sock"
    s = _settings(tmp_path, sock)
    sup = Supervisor(s)
    real = os.chmod

    def boom(*a, **k):
        raise OSError(errno.EIO, "simulated")

    monkeypatch.setattr(supervisor_mod.os, "chmod", boom)
    finished, err = _attempt(sup)
    assert finished and err is not None
    assert not (_run_dir(s) / "supervisor.lock").exists(), "the lock leaked"
    monkeypatch.setattr(supervisor_mod.os, "chmod", real)
    finished, err = _attempt(sup)
    assert finished and err is None, err
    sup.cleanup()
