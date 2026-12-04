"""Run the scale gate end to end and print the six audit lines.

    uv run --extra graph python scripts/graph_scale_gate/orchestrate.py --dispatch fake

Choreography: dev server (own sqlite db) -> singleton worker -> two client processes ->
wait for the owner pause and 30 completed children -> SIGKILL client 1 -> stop and restart
the server on the same db -> restart client 1 (it re-attaches) -> owner signal -> drain ->
shut everything down -> ingest runtime errors -> audit_gate.py report.
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import json
import os
import re
import secrets
import shutil
import signal
import socket
import stat
import subprocess
import sys
import threading
import time
import weakref
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[1]
sys.path.insert(0, str(HERE))

from gate_common import (  # noqa: E402
    MIN_SECRET,
    PAUSED_WORKFLOW,
    REAL_BAR,
    ROOTS,
    audit,
    build_plan,
    digest_of,
    real_barred,
    secret_variants,
    snapshot_file,
)

DYNAMIC_CONFIG = (
    "matching.useNewMatcher=true", "matching.enableFairness=true",
    "matching.numTaskqueueReadPartitions=1", "matching.numTaskqueueWritePartitions=1",
)
SERVER_PATTERN = re.compile(
    r"database is locked|history corruption|corrupt(?:ed)? history|"
    r"matcher.{0,80}(?:error|failed|panic)|(?:error|failed|panic).{0,80}matcher",
    re.IGNORECASE)
ENV_ALLOW = ("PATH", "HOME", "LANG", "TERM", "TMPDIR")
PS_TIMEOUT = 30
AUDIT_TIMEOUT = 600
_SIGS = (signal.SIGTERM, signal.SIGHUP, signal.SIGINT)
PYTHON_PATTERN = re.compile(r"Traceback \(most recent call last\)|^(ERROR|CRITICAL)\b")


def _base_env() -> dict[str, str]:
    """The one allowlisted environment every child starts from (no provider keys)."""
    return {k: os.environ[k] for k in ENV_ALLOW if k in os.environ}


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


_CONFIG_DIGESTS: dict[str, str] = {}  # sha256 (or 'absent') of each file resolve_config parsed
_SHORT_LITERALS: list[str] = []  # provider names whose literal api_key is too short to redact
_LANE_KEYS: list[str] = []  # api_key_env names of the lane_caps providers (last resolve_config)


def provider_key_names() -> list[str]:
    """Names (never values) of the `api_key_env` variables the loaded config declares."""
    return resolve_config()[0]


RESERVED_KEY_ENV = re.compile(
    r"^(LC_|PYTHON|LD_|DYLD_|SSL_)|(^|_)PROXY$|^(PATH|HOME|IFS|LANG|TERM|TMPDIR)$",
    re.IGNORECASE)
GATE_LANES = ("omlx", "deepseek")


def resolve_config() -> tuple[list[str], list[str], list[str], Path]:
    """Resolve the config once: (key names, literal api_key values, absolute config files, trace).

    Only the user config and the SUBAGENT_CONFIG file are layered (project_root=None, so
    REPO/.subagent/config.toml, a writable runtime location, is never read). The worker is given
    the file list and the trace path and discovers nothing itself."""
    try:
        from subagent import config
    except ImportError:
        sys.path.insert(0, str(REPO / "src"))
        from subagent import config
    from gate_dispatch import _abs_trace

    paths = [Path(os.path.abspath(p)) for p in config.config_paths(None)]
    # each file is read once: the digest recorded below and the settings parsed here are of
    # the same bytes (a link raises OSError and refuses the run)
    snapshots = [(p, snapshot_file(p)) for p in paths]
    global _CONFIG_DIGESTS
    _CONFIG_DIGESTS = {str(p): digest_of(data) for p, data in snapshots}
    here = os.getcwd()
    os.chdir(REPO)  # relative values in the files resolve against REPO, as in the worker
    try:
        settings = config.load_blobs(snapshots)
        trace = _abs_trace(settings)
    finally:
        os.chdir(here)
    names = sorted({n for cfg in settings.providers.values() for n in cfg.api_key_envs})
    global _LANE_KEYS
    lanes = [settings.providers[lane] for lane in GATE_LANES if lane in settings.providers]
    # Only the lane providers' keys go to the worker; a config with none forwards none.
    _LANE_KEYS = sorted({n for c in lanes for n in c.api_key_envs})
    global _SHORT_LITERALS
    _SHORT_LITERALS = sorted(name for name, c in settings.providers.items()
                             if getattr(c, "api_key_default", None)
                             and len(c.api_key_default.strip()) < MIN_SECRET)
    literals = sorted({cfg.api_key_default for cfg in settings.providers.values()
                       if getattr(cfg, "api_key_default", None)}, key=len, reverse=True)
    return names, literals, [str(p) for p in paths], trace


def _drop_gate_config(value: str) -> None:
    if os.environ.get("GATE_CONFIG") == value:
        del os.environ["GATE_CONFIG"]


def alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def descendants(pid: int) -> list[int]:
    try:
        out = subprocess.run(["ps", "-axo", "pid=,ppid="], capture_output=True, text=True,
                             check=False, timeout=PS_TIMEOUT, env=_base_env()).stdout
    except subprocess.TimeoutExpired:
        return []  # treat as no descendants so shutdown goes on
    children: dict[int, list[int]] = {}
    for line in out.splitlines():
        parts = line.split()
        if len(parts) == 2:
            children.setdefault(int(parts[1]), []).append(int(parts[0]))
    found: list[int] = []
    todo = [pid]
    while todo:
        for child in children.get(todo.pop(), []):
            found.append(child)
            todo.append(child)
    return found


@contextlib.contextmanager
def _signals_blocked() -> Any:
    """Defer SIGTERM/SIGHUP/SIGINT so a signal cannot land between Popen and tracking the pid."""
    sigs = {signal.SIGTERM, signal.SIGHUP, signal.SIGINT}
    old = signal.pthread_sigmask(signal.SIG_BLOCK, sigs)
    try:
        yield
    finally:
        signal.pthread_sigmask(signal.SIG_SETMASK, old)


def _unblock() -> None:
    """Runs in the child before exec: the parent's blocked-signal mask must not leak into it."""
    signal.pthread_sigmask(signal.SIG_SETMASK, ())


class Aborted(BaseException):
    """Raised from SIGTERM/SIGHUP/SIGINT so the run unwinds into `shutdown`."""


def _killpg(proc: subprocess.Popen[Any], sig: int) -> None:
    # Every child starts its own session, so its pid is its process-group id.
    try:
        os.killpg(proc.pid, sig)
    except (ProcessLookupError, PermissionError):
        with contextlib.suppress(OSError):
            os.kill(proc.pid, sig)


def stop(proc: subprocess.Popen[Any] | None, grace: float = 30.0) -> None:
    if proc is None or proc.poll() is not None:
        return
    _killpg(proc, signal.SIGTERM)
    try:
        proc.wait(grace)
    except subprocess.TimeoutExpired:
        _killpg(proc, signal.SIGKILL)
        with contextlib.suppress(subprocess.TimeoutExpired):
            proc.wait(10)


def read_events(log: Path) -> list[dict[str, Any]]:
    events = []
    if log.exists():
        for line in log.read_text(encoding="utf-8", errors="replace").splitlines():
            try:
                events.append(json.loads(line))
            except json.JSONDecodeError:
                continue
    return events


def wait_for(cond: Any, timeout: float, what: str, procs: list[subprocess.Popen[Any]]) -> None:
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if cond():
            return
        for proc in procs:
            if proc.poll() not in (None, 0):
                raise RuntimeError(f"a process exited with {proc.returncode} while waiting "
                                   f"for {what}")
        time.sleep(0.2)
    raise RuntimeError(f"timed out waiting for {what}")


class Gate:
    def __init__(self, args: argparse.Namespace) -> None:
        self.args = args
        stamp = time.strftime("%Y%m%d-%H%M%S")
        self.run_dir = (Path(args.run_root) / f"gate-{args.dispatch}-{stamp}").resolve()
        self.run_dir.mkdir(parents=True, mode=0o700)
        os.chmod(self.run_dir, 0o700)
        self.audit_log = self.run_dir / "audit.jsonl"
        self.port = args.port or free_port()
        self.temporal = os.environ.get("TEMPORAL_BIN") or shutil.which("temporal") or "temporal"
        self.server: subprocess.Popen[Any] | None = None
        self.worker: subprocess.Popen[Any] | None = None
        self.clients: dict[str, subprocess.Popen[Any]] = {}
        self.tracked: set[int] = set()
        # Children get an allowlisted environment, not the parent's (no stray secrets).
        base = _base_env()
        self.env = {**base, "GATE_AUDIT_LOG": str(self.audit_log),
                    "GATE_CONFIG": str(self.run_dir / "config.json"),
                    "PYTHONUNBUFFERED": "1"}
        # Only the worker child (real dispatch) also gets the provider key variables that are
        # set here. Names only are ever logged; values never.
        self.worker_env = dict(self.env)
        self.secrets: list[str] = []
        keys: list[str] = []
        cfg_paths: list[str] = []
        real_trace: Path | None = None
        self.trace: Path | None = None
        self._pumps: list[threading.Thread] = []
        self.unscannable: list[str] = []  # run-dir files that are links, special or unreadable
        self.scan_errors: list[str] = []  # directories the scan could not read
        self.scrubbed: list[str] = []  # run-dir files in which a key value had to be removed
        if args.dispatch == "real":
            declared, literals, cfg_paths, real_trace = resolve_config()
            reserved = set(self.env) | set(ENV_ALLOW) | {"SUBAGENT_CONFIG", "XDG_CONFIG_HOME"}
            # only the lane providers (omlx, deepseek) get a key forwarded; others never do
            lane_declared = [n for n in declared if n in _LANE_KEYS]
            clash = sorted(n for n in lane_declared
                           if n in reserved or RESERVED_KEY_ENV.search(n))
            if clash:  # refused before any child starts; names only
                raise SystemExit("refused: api_key_env names collide with variables the gate "
                                 f"sets itself or runtime variables: {', '.join(clash)}")
            keys = [n for n in lane_declared if os.environ.get(n)]
            self.secrets = secret_variants({os.environ[n] for n in keys} | set(literals))
            if _SHORT_LITERALS:  # provider names only, never the value
                print("literal api_key too short to redact, provider(s): "
                      f"{', '.join(_SHORT_LITERALS)}", flush=True)
            names = list(keys)
            xdg = os.environ.get("XDG_CONFIG_HOME", "").strip()
            if xdg and (Path(xdg).expanduser() / "subagent" / "config.toml").is_file():
                os.environ["XDG_CONFIG_HOME"] = os.path.abspath(os.path.expanduser(xdg))
                names.append("XDG_CONFIG_HOME")  # for the worker's own children; it reads none
            if os.environ.get("SUBAGENT_CONFIG", "").strip():
                os.environ["SUBAGENT_CONFIG"] = os.path.abspath(
                    os.path.expanduser(os.environ["SUBAGENT_CONFIG"].strip()))
                names.append("SUBAGENT_CONFIG")
            for name in names:
                self.worker_env[name] = os.environ[name]
            print(f"worker environment passes: {', '.join(names) or 'no extra variables'}",
                  flush=True)
        os.environ.update(GATE_AUDIT_LOG=self.env["GATE_AUDIT_LOG"])
        self.cfg: dict[str, Any] = {
            "address": f"127.0.0.1:{self.port}", "run_dir": str(self.run_dir),
            "ledger_db": str(self.run_dir / "ledger.sqlite3"),
            "lane_caps": {"omlx": 1, "deepseek": 1},
            "estimates": {"omlx": args.omlx_estimate, "deepseek": args.deepseek_estimate},
            "budget_cap_usd": args.budget_cap, "max_attempts": 2, "dispatch": args.dispatch,
            "key_names": list(keys),  # names only; the worker redacts the values it holds
        }
        if args.dispatch == "real":  # resolved once here; the worker reads these, nothing else
            given = getattr(args, "trace", None)
            self.trace = Path(os.path.abspath(given)) if given else real_trace
            self.cfg["config_paths"] = cfg_paths
            self.cfg["config_sha256"] = {p: _CONFIG_DIGESTS[p] for p in cfg_paths}
            self.cfg["short_literal_providers"] = list(_SHORT_LITERALS)
            self.cfg["trace_path"] = str(self.trace)
        if args.dispatch == "real":  # the orchestrator's own audit() must redact too
            os.environ["GATE_CONFIG"] = self.env["GATE_CONFIG"]
            # the variable belongs to this Gate: drop it when the Gate goes (never a later one's)
            weakref.finalize(self, _drop_gate_config, self.env["GATE_CONFIG"])
            Path(self.env["GATE_CONFIG"]).write_text(json.dumps(self.cfg), encoding="utf-8")

    # -- processes -------------------------------------------------------
    def log(self, name: str) -> Any:
        fd = os.open(self.run_dir / name,
                     os.O_WRONLY | os.O_APPEND | os.O_CREAT | os.O_NOFOLLOW, 0o600)
        return os.fdopen(fd, "ab")  # held by the child; a symlinked log raises OSError

    def start_server(self, restart: bool) -> None:
        started = time.monotonic()
        cmd = [self.temporal, "server", "start-dev", "--ip", "127.0.0.1",
               "--port", str(self.port), "--headless",
               "--db-filename", str(self.run_dir / "temporal.db")]
        for item in DYNAMIC_CONFIG:
            cmd += ["--dynamic-config-value", item]
        with _signals_blocked():
            self.server = subprocess.Popen(cmd, stdout=self.log("server.log"),
                                           stderr=subprocess.STDOUT, env=self.env,
                                           start_new_session=True, preexec_fn=_unblock)
            self.tracked.add(self.server.pid)
        asyncio.run(self._health(started))
        audit("server_ready", pid=self.server.pid, restart=restart,
              cold_start_seconds=round(time.monotonic() - started, 3))

    async def _health(self, started: float, timeout: float = 60.0) -> None:
        from temporalio.client import Client
        while time.monotonic() - started < timeout:
            if self.server is not None and self.server.poll() is not None:
                raise RuntimeError("the Temporal dev server exited while starting")
            try:
                await asyncio.wait_for(Client.connect(self.cfg["address"]), timeout=0.5)
                return
            except Exception:  # noqa: BLE001 - not up yet
                await asyncio.sleep(0.1)
        raise RuntimeError("Temporal dev server not reachable")

    def stop_server(self) -> None:
        if self.server is None:
            return
        pid = self.server.pid
        self.tracked.update(descendants(pid))
        stop(self.server)
        self.server = None
        audit("server_stopped", pid=pid)

    def redact(self, text: bytes) -> bytes:
        for secret in self.secrets:  # longest first, so a prefix value cannot leave a tail
            text = text.replace(os.fsencode(secret), b"[redacted]")
        return text

    def _under_run_dir(self, path: Path) -> bool:
        """Lexically (no symlink followed) inside the run dir."""
        try:
            return Path(os.path.abspath(path)).is_relative_to(self.run_dir)
        except ValueError:
            return False

    def scrub_file(self, path: Path) -> bool:
        """Second line of defence: replace any key value left in a finished run-dir file.

        No link is followed anywhere: every parent under the run dir is a directory descriptor
        opened O_NOFOLLOW, the file is checked with lstat and opened O_NOFOLLOW, and a link, a
        special file or anything unreadable is never read: it is reported (True) and listed in
        self.unscannable. A file outside the run dir is only scanned, never modified. Returns
        True when a key value (or an unscannable file) is left that the gate cannot repair."""
        if not self.secrets:
            return False
        if not self._under_run_dir(path):
            return self._scan_outside(path)
        rel = Path(os.path.abspath(path)).relative_to(self.run_dir)
        try:
            dir_fd = os.open(self.run_dir, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        except OSError:
            return self._unscannable(path)
        try:
            for part in rel.parts[:-1]:
                try:
                    st = os.lstat(part, dir_fd=dir_fd)
                except FileNotFoundError:
                    return False
                if not stat.S_ISDIR(st.st_mode):  # a symlinked or special parent
                    return self._unscannable(path)
                nxt = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=dir_fd)
                os.close(dir_fd)
                dir_fd = nxt
            name = rel.name
            try:
                st = os.lstat(name, dir_fd=dir_fd)
            except FileNotFoundError:
                return False
            if not stat.S_ISREG(st.st_mode):
                return self._unscannable(path)
            fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=dir_fd)
            with os.fdopen(fd, "rb") as handle:
                if not stat.S_ISREG(os.fstat(handle.fileno()).st_mode):
                    return self._unscannable(path)
                data = handle.read()
            clean = self.redact(data)
            if clean == data:
                return False
            self.scrubbed.append(name)
            for _ in range(8):  # an unpredictable temp name, created exclusively: it can never
                tmp = f".{name}.{secrets.token_hex(8)}.tmp"  # replace an existing file
                try:
                    out_fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
                                     0o600, dir_fd=dir_fd)
                    break
                except FileExistsError:
                    continue
            else:
                return self._unscannable(path)
            try:
                with os.fdopen(out_fd, "wb") as out:
                    out.write(clean)
                os.replace(tmp, name, src_dir_fd=dir_fd, dst_dir_fd=dir_fd)
            except OSError:
                with contextlib.suppress(OSError):
                    os.unlink(tmp, dir_fd=dir_fd)
                return self._unscannable(path)
            return False
        except OSError:
            return self._unscannable(path)
        finally:
            os.close(dir_fd)

    def _unscannable(self, path: Path) -> bool:
        self.unscannable.append(Path(os.path.abspath(path)).name)
        return True

    def _scan_outside(self, path: Path) -> bool:
        """Read-only scan of a file outside the run dir (an external trace): no link followed."""
        try:
            st = os.lstat(path)
        except FileNotFoundError:
            return False
        except OSError:
            return self._unscannable(path)
        if not stat.S_ISREG(st.st_mode):
            return self._unscannable(path)
        try:
            fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
            with os.fdopen(fd, "rb") as handle:
                data = handle.read()
        except OSError:
            return self._unscannable(path)
        return self.redact(data) != data

    def _pump(self, src: Any, name: str) -> None:
        """Copy the worker's output to its log with every passed key value replaced."""
        signal.pthread_sigmask(signal.SIG_BLOCK, _SIGS)  # signals belong to the main thread
        try:
            with src, self.log(name) as out:
                for line in iter(src.readline, b""):
                    out.write(self.redact(line))
                    out.flush()
        except (OSError, ValueError):
            pass

    def spawn(self, name: str, *argv: str) -> subprocess.Popen[Any]:
        piped = self.args.dispatch == "real" and argv[0] == "gate_worker.py"
        with _signals_blocked():
            proc = subprocess.Popen([sys.executable, str(HERE / argv[0]), *argv[1:]],
                                    cwd=REPO,
                                    env=self.worker_env if argv[0] == "gate_worker.py"
                                    else self.env,
                                    stdout=subprocess.PIPE if piped else self.log(f"{name}.log"),
                                    stderr=subprocess.STDOUT, start_new_session=True,
                                    preexec_fn=_unblock)
            self.tracked.add(proc.pid)
            if piped and getattr(proc, "stdout", None) is not None:
                thread = threading.Thread(target=self._pump, args=(proc.stdout, f"{name}.log"),
                                          daemon=True)
                thread.start()  # started with the signals blocked, so it inherits that mask
                self._pumps.append(thread)
        return proc

    # -- the run ---------------------------------------------------------
    def completed(self) -> int:
        return sum(1 for e in read_events(self.audit_log)
                   if e.get("type") == "child_end" and e.get("outcome") == "completed")

    def seen(self, kind: str) -> bool:
        return any(e.get("type") == kind for e in read_events(self.audit_log))

    def run(self) -> int:
        a = self.args
        if real_barred(self.cfg):  # the bar holds here too, before any file or process
            print(REAL_BAR, file=sys.stderr, flush=True)
            return 2
        entries, specs = build_plan(a.deepseek_total)
        (self.run_dir / "specs.json").write_text(json.dumps(specs), encoding="utf-8")
        (self.run_dir / "config.json").write_text(json.dumps(self.cfg), encoding="utf-8")
        given = getattr(a, "trace", None)
        trace = (self.trace if a.dispatch == "real"
                 else Path(given) if given else self.run_dir / "fake_trace.jsonl")
        audit("config", lane_caps=self.cfg["lane_caps"], budget_cap_usd=a.budget_cap,
              planned_children=len(entries), planned_roots=len(ROOTS))
        for root in ROOTS:
            audit("plan", requests=[e for e in entries if e["root_id"] == root])
        print(f"run dir: {self.run_dir}", flush=True)

        def on_signal(signum: int, _frame: Any) -> None:
            for sig in _SIGS:  # a second signal must not cut shutdown
                signal.signal(sig, signal.SIG_IGN)
            raise Aborted(signal.Signals(signum).name)

        previous = {sig: signal.signal(sig, on_signal) for sig in _SIGS}
        try:
            self.start_server(restart=False)
            self.worker = self.spawn("worker", "gate_worker.py")
            wait_for(lambda: self.seen("worker_started"), 120, "worker_started", [self.worker])
            self.clients["root-1"] = self.spawn("client-root-1", "gate_client.py", "submit",
                                                "--root-id", "root-1")
            self.clients["root-2"] = self.spawn("client-root-2", "gate_client.py", "submit",
                                                "--root-id", "root-2")
            wait_for(lambda: self.seen("owner_paused") and self.completed() >= 30,
                     a.timeout, "owner_paused and 30 completed children",
                     [self.worker, *self.clients.values()])
            victim = self.clients["root-1"]
            victim.kill()
            victim.wait(30)
            audit("client_killed", client_pid=victim.pid, signal="SIGKILL")
            self.stop_server()
            self.start_server(restart=True)
            restarted = self.spawn("client-root-1-restarted", "gate_client.py", "submit",
                                   "--root-id", "root-1", "--restarted")
            self.clients["root-1"] = restarted
            wait_for(lambda: self.seen("client_restarted"), 120, "client_restarted",
                     [self.worker, restarted])
            subprocess.run([sys.executable, str(HERE / "gate_client.py"), "signal",
                            "--workflow-id", PAUSED_WORKFLOW], cwd=REPO, env=self.env,
                           check=True, stdout=self.log("signal.log"), stderr=subprocess.STDOUT,
                           timeout=120)
            for name, proc in self.clients.items():
                try:
                    proc.wait(a.timeout)
                except subprocess.TimeoutExpired as exc:
                    raise RuntimeError(f"client {name} did not finish") from exc
            wait_for(lambda: sum(1 for e in read_events(self.audit_log)
                                 if e.get("type") == "root_done") >= len(ROOTS), 60,
                     "root_done x2", [])
        except (Exception, Aborted) as exc:  # noqa: BLE001 - report, then shut down and audit
            print(f"ABORT: {type(exc).__name__}: {exc}", file=sys.stderr, flush=True)
        finally:
            try:
                with _signals_blocked():  # no signal can land before SIG_IGN is in place
                    for sig in _SIGS:
                        signal.signal(sig, signal.SIG_IGN)
            finally:
                try:
                    self.shutdown()
                finally:
                    for sig, handler in previous.items():
                        signal.signal(sig, handler)
        return self.report(trace)

    def shutdown(self) -> None:
        for proc in self.clients.values():
            if proc.poll() is None:
                self.tracked.update(descendants(proc.pid))
                _killpg(proc, signal.SIGKILL)
                with contextlib.suppress(subprocess.TimeoutExpired):
                    proc.wait(10)
        if self.worker is not None:
            self.tracked.update(descendants(self.worker.pid))
            stop(self.worker, 120.0)
        if self.server is not None:
            self.tracked.update(descendants(self.server.pid))
            stop(self.server)
        end = time.monotonic() + 10
        orphans = sorted(p for p in self.tracked if alive(p))
        while orphans and time.monotonic() < end:
            time.sleep(0.5)
            orphans = sorted(p for p in self.tracked if alive(p))
        for pid in orphans:  # reported as orphans, then removed so none are left behind
            with contextlib.suppress(OSError):
                os.kill(pid, signal.SIGKILL)
        for thread in self._pumps:
            thread.join(5)
        audit("shutdown", clean=not orphans, orphan_pids=orphans)

    def _read_log(self, name: str) -> bytes | None:
        """A top-level run-dir log, read once with no link followed; None for a missing,
        linked or special file (the leak scan reports a link)."""
        path = self.run_dir / name
        try:
            if not stat.S_ISREG(os.lstat(path).st_mode):
                return None
            fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
            with os.fdopen(fd, "rb") as handle:
                return handle.read()
        except OSError:
            return None

    def ingest_errors(self) -> None:
        for name, pattern in (("server.log", SERVER_PATTERN), ("worker.log", PYTHON_PATTERN),
                              ("client-root-1.log", PYTHON_PATTERN),
                              ("client-root-2.log", PYTHON_PATTERN),
                              ("client-root-1-restarted.log", PYTHON_PATTERN),
                              ("signal.log", PYTHON_PATTERN)):
            data = self._read_log(name)
            if data is None:
                continue
            text = self.redact(data).decode("utf-8", errors="replace")
            for number, line in enumerate(text.splitlines(), 1):
                if pattern.search(line):
                    audit("runtime_error", source=name, line=number, detail=line[:300])

    def _scan_targets(self, trace: Path) -> list[Path]:
        """Every entry under the run dir (no link followed, links and special files included so
        they are reported) except the two databases and their sidecars at the run-dir root, plus
        the audit log and the trace wherever they are. A directory that cannot be read is
        recorded in self.scan_errors."""
        found: list[Path] = [self.audit_log, trace]
        databases = {f"{base}{suffix}" for base in ("ledger.sqlite3", "temporal.db")
                     for suffix in ("", "-wal", "-shm", "-journal")}

        def walk(directory: Path) -> None:
            try:
                with os.scandir(directory) as entries:
                    listing = sorted(entries, key=lambda e: e.name)
            except OSError:
                self.scan_errors.append(str(directory.relative_to(self.run_dir)) or ".")
                return
            for entry in listing:
                path = Path(entry.path)
                if entry.is_dir(follow_symlinks=False):
                    walk(path)
                elif directory == self.run_dir and entry.name in databases:
                    continue
                elif path not in found:
                    found.append(path)

        walk(self.run_dir)
        return found

    def report(self, trace: Path) -> int:
        self.ingest_errors()
        leaked = [p for p in self._scan_targets(trace) if self.scrub_file(p)]
        print(f"audit log: {self.audit_log}\ntrace: {trace}", flush=True)
        for path in leaked:
            if path.name in self.unscannable:
                print(f"FAIL: {path.name} is a link, a special file or unreadable; "
                      "not scanned", flush=True)
            else:
                print(f"FAIL: a passed key value is present in {path.name} (outside the run "
                      "dir; not modified)", flush=True)
        for name in self.scan_errors:
            print(f"FAIL: directory {name} could not be scanned", flush=True)
        for name in self.scrubbed:
            print(f"FAIL: a passed key value was found and removed from {name} "
                  "(inside the run dir)", flush=True)
        proc = subprocess.run([sys.executable, str(HERE / "audit_gate.py"), "report",
                               "--log", str(self.audit_log), "--trace", str(trace)],
                              check=False, timeout=AUDIT_TIMEOUT, env=self.env)
        failed = leaked or self.scrubbed or self.scan_errors
        return proc.returncode or (1 if failed else 0)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--dispatch", choices=["fake", "real"], default="fake")
    parser.add_argument("--trace", help="subagent trace to audit (real: the Settings trace; "
                        "fake: the fake trace in the run dir)")
    parser.add_argument("--run-root", default=str(HERE / ".runs"))
    parser.add_argument("--port", type=int, default=0, help="0 picks a free port")
    parser.add_argument("--deepseek-total", type=int, default=20)
    parser.add_argument("--budget-cap", type=float, default=0.30)
    parser.add_argument("--deepseek-estimate", type=float, default=0.05)
    parser.add_argument("--omlx-estimate", type=float, default=0.0)
    parser.add_argument("--timeout", type=float, default=None)
    args = parser.parse_args()
    if args.dispatch == "real":
        print("real mode is barred until package N3f merges (decisions S140)", file=sys.stderr)
        return 2
    if args.timeout is None:
        args.timeout = 600.0 if args.dispatch == "fake" else 14400.0
    return Gate(args).run()


if __name__ == "__main__":
    sys.exit(main())
