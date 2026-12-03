"""FLK-2: one approval Supervisor per run, enforced by the code (FL1-FL3).

Fixed interface the builder must provide (tests pin exactly this):
  * `Settings.run_id: str | None = None` (new frozen-dataclass field). None means the
    process serves no run (no lock).
  * `Supervisor.serve()` claims `<settings.session_root>/runs/<run_id>/supervisor.lock`
    with O_CREAT|O_EXCL BEFORE it binds its socket. The file holds JSON
    {"pid": <int>, "socket": "<approval socket path>"}.
  * A second `serve()` for the same session_root and run_id while the holder's pid is alive
    raises RuntimeError whose text names the second socket path, logs a WARNING on logger
    "sam" naming it, and never binds that socket. The process may be the runner or a detached
    process outside its tree: the lock is on disk, not in memory.
  * A lock whose pid is dead is stale and is replaced. `Supervisor.cleanup()` removes the
    lock when its pid is this process's.
  * `subagent run --run-id ID` (the background runner) sets `Settings.run_id = ID`, so a
    live background run holds `<session_root>/runs/ID/supervisor.lock` with the runner's pid.
"""

from __future__ import annotations

import dataclasses
import json
import logging
import os
import subprocess
import sys
import tempfile
import textwrap
import threading
import time
import unittest
from pathlib import Path

import anyio
import pytest

from subagent.config import Settings
from subagent.guard.supervisor import Supervisor
from tests.conftest import make_settings
from tests.loop.helpers import Sandbox, for_drivers, need

RUN = "run-flk2"


def _short_dir() -> Path:
    return Path(tempfile.mkdtemp(prefix="flk2-", dir="/tmp"))


def _settings(tmp_path: Path, sock: Path, run_id: str | None = RUN, session_root: Path | None = None):
    base = make_settings(tmp_path)
    extra = {} if run_id is None else {"run_id": run_id}  # None: the field is not touched
    return dataclasses.replace(
        base, session_root=session_root or tmp_path / "sessions", approval_socket=str(sock),
        **extra)


class _Served:
    """Run Supervisor.serve in a thread until the context exits."""

    def __init__(self, settings):
        self.supervisor = Supervisor(settings)
        self.error: BaseException | None = None
        self._stop = threading.Event()
        self._ready = threading.Event()
        self._thread = threading.Thread(target=self._run, daemon=True)

    def _run(self):
        async def main():
            async with anyio.create_task_group() as tg:
                await tg.start(self.supervisor.serve)
                self._ready.set()
                while not self._stop.is_set():
                    await anyio.sleep(0.05)
                tg.cancel_scope.cancel()

        try:
            anyio.run(main)
        except BaseException as exc:  # noqa: BLE001
            self.error = exc
            self._ready.set()

    def __enter__(self):
        self._thread.start()
        assert self._ready.wait(10), "supervisor did not start"
        assert self.error is None, self.error
        return self

    def __exit__(self, *_exc):
        self._stop.set()
        self._thread.join(timeout=5)
        self.supervisor.cleanup()


def _lock(settings) -> Path:
    return Path(settings.session_root) / "runs" / settings.run_id / "supervisor.lock"


def _second_serve(settings) -> BaseException | None:
    """Start a second serve for `settings`; return what it raised (None if it bound)."""
    box: list[BaseException | None] = []

    def attempt():
        async def main():
            async with anyio.create_task_group() as tg:
                await tg.start(Supervisor(settings).serve)
                await anyio.sleep(0.3)
                tg.cancel_scope.cancel()

        try:
            anyio.run(main)
            box.append(None)
        except BaseException as exc:  # noqa: BLE001
            leaves = [exc]
            while leaves and isinstance(leaves[0], BaseExceptionGroup):
                leaves = [*leaves[0].exceptions, *leaves[1:]]
            box.append(next((e for e in leaves if isinstance(e, RuntimeError)), exc))

    t = threading.Thread(target=attempt)
    t.start()
    t.join(15)
    return box[0] if box else RuntimeError("second serve hung")


@pytest.fixture
def sam_records():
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


def test_fl2_settings_has_a_run_id_field():
    """FL2a: Settings carries `run_id` (default None)."""
    fields = {f.name: f for f in dataclasses.fields(Settings)}
    assert "run_id" in fields and fields["run_id"].default is None


def test_fl2_serve_takes_the_per_run_lock_and_cleanup_releases_it(tmp_path):
    """FL2b: serve writes {"pid","socket"} to <session_root>/runs/<run_id>/supervisor.lock before binding; cleanup removes it."""
    sock = _short_dir() / "a.sock"
    s = _settings(tmp_path, sock)
    with _Served(s):
        info = json.loads(_lock(s).read_text())
        assert info == {"pid": os.getpid(), "socket": str(sock)}
    assert not _lock(s).exists()


def test_fl1_second_supervisor_in_the_same_process_is_refused_and_logged(tmp_path, sam_records):
    """FL1a: a second Supervisor for the same run, in the runner process, raises RuntimeError naming its socket, logs a WARNING naming it, and never binds it."""
    first, second = _short_dir() / "a.sock", _short_dir() / "b.sock"
    with _Served(_settings(tmp_path, first)):
        err = _second_serve(_settings(tmp_path, second))
    assert isinstance(err, RuntimeError), err
    assert str(second) in str(err)
    assert not second.exists()
    assert [r for r in sam_records if r.levelno >= logging.WARNING and str(second) in r.getMessage()]


_DETACHED = textwrap.dedent("""
    import dataclasses, sys
    from pathlib import Path
    import anyio
    from subagent import config
    from subagent.guard.supervisor import Supervisor
    cfg, session_root, sock, run_id = sys.argv[1:5]
    config.configure_logging("info")
    s = dataclasses.replace(config.load(extra=Path(cfg)), session_root=Path(session_root),
                            approval_socket=sock, run_id=run_id)
    async def main():
        async with anyio.create_task_group() as tg:
            await tg.start(Supervisor(s).serve)
            await anyio.sleep(0.5)
            tg.cancel_scope.cancel()
    try:
        anyio.run(main)
    except Exception as exc:
        print("REFUSED", exc, file=sys.stderr)
        sys.exit(3)
    print("SERVED")
""")


def test_fl1_second_supervisor_in_a_detached_process_is_refused_and_logged(tmp_path):
    """FL1b: the same from a detached process outside the runner's tree: it exits non-zero, its log names the second socket, and it never binds it."""
    first, second = _short_dir() / "a.sock", _short_dir() / "b.sock"
    s = _settings(tmp_path, first)
    with _Served(s):
        proc = subprocess.run(
            [sys.executable, "-c", _DETACHED, str(tmp_path / "subagent.toml"),
             str(s.session_root), str(second), RUN],
            capture_output=True, text=True, timeout=60, start_new_session=True)
    assert proc.returncode == 3, (proc.returncode, proc.stdout, proc.stderr)
    assert str(second) in proc.stderr
    assert not second.exists()


def test_fl2_stale_lock_of_a_dead_pid_is_replaced(tmp_path):
    """FL2c: a lock whose pid is dead does not block a new serve, and is rewritten with the new holder."""
    dead = subprocess.Popen([sys.executable, "-c", "pass"])
    dead.wait()
    sock = _short_dir() / "a.sock"
    s = _settings(tmp_path, sock)
    _lock(s).parent.mkdir(parents=True)
    _lock(s).write_text(json.dumps({"pid": dead.pid, "socket": "/old.sock"}))
    with _Served(s):
        assert json.loads(_lock(s).read_text())["pid"] == os.getpid()


def test_fl2_concurrent_claims_have_exactly_one_winner(tmp_path):
    """FL2d: two serves racing for the same run: exactly one binds, the other is refused."""
    a, b = _short_dir() / "a.sock", _short_dir() / "b.sock"
    results: dict[str, BaseException | None] = {}

    def go(name, sock):
        results[name] = _second_serve(_settings(tmp_path, sock))

    threads = [threading.Thread(target=go, args=("a", a)), threading.Thread(target=go, args=("b", b))]
    for t in threads:
        t.start()
    for t in threads:
        t.join(20)
    refused = [n for n, e in results.items() if isinstance(e, RuntimeError)]
    assert len(refused) == 1, results


def test_fl3_single_supervisor_runs_normally_and_sequential_reuse_works(tmp_path):
    """FL3a: one supervisor per run serves, a different run id serves beside it, and after cleanup the same run id can serve again."""
    a, b, c = (_short_dir() / n for n in ("a.sock", "b.sock", "c.sock"))
    with _Served(_settings(tmp_path, a)) as one:
        assert a.is_socket() and (a.stat().st_mode & 0o777) == 0o600
        with _Served(_settings(tmp_path, b, run_id="other-run")):
            assert b.is_socket()
        assert one.error is None
    assert not a.exists()
    with _Served(_settings(tmp_path, c)):
        assert c.is_socket()


def test_fl3_no_run_id_means_no_lock_and_two_servers_coexist(tmp_path):
    """FL3b: run_id None (not a run): no lock is taken, and two supervisors on different sockets both serve, as today."""
    a, b = _short_dir() / "a.sock", _short_dir() / "b.sock"
    with _Served(_settings(tmp_path, a, run_id=None)), _Served(_settings(tmp_path, b, run_id=None)):
        assert a.is_socket() and b.is_socket()
    assert not (tmp_path / "sessions" / "runs").exists()


@need("git", "node", "npm")
class BackgroundRunLock(Sandbox):
    def test_fl2_background_run_holds_the_lock_for_the_runner_pid_and_finishes_done(self):
        """FL2e / FL3c: a live background run holds <session_root>/runs/<run id>/supervisor.lock with the runner's pid; the run still finishes done."""
        root = self.node_project()
        code, started = self.delegate(
            "run", "--plan", ".subagent/PLAN.md", "--background", cwd=root, scenario="slow")
        self.assertEqual((code, started["status"]), (0, "started"))
        runner = json.loads((root / ".subagent" / "current.json").read_text())["pid"]
        lock = self.tmp / "sessions" / "runs" / started["run_id"] / "supervisor.lock"
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline and not lock.is_file():
            time.sleep(0.05)
        self.assertTrue(lock.is_file(), f"no lock at {lock}")
        self.assertEqual(json.loads(lock.read_text())["pid"], runner)
        code, done = self.delegate("wait", "--timeout", "60", cwd=root)
        self.assertEqual((code, done["status"]), (0, "done"))

    def test_fl3_background_run_without_a_second_supervisor_is_unchanged(self):
        """FL3c: a normal single-supervisor background run starts and finishes done, as before."""
        root = self.node_project()
        code, started = self.delegate(
            "run", "--plan", ".subagent/PLAN.md", "--background", cwd=root, scenario="slow")
        self.assertEqual((code, started["status"]), (0, "started"))
        code, done = self.delegate("wait", "--timeout", "60", cwd=root)
        self.assertEqual((code, done["status"]), (0, "done"))


for_drivers(BackgroundRunLock)

if __name__ == "__main__":
    unittest.main()
