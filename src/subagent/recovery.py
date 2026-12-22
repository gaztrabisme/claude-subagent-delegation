"""Read durable run evidence without reopening any provider session."""

from __future__ import annotations

import contextlib
import fcntl
import json
import os
import re
import stat
from pathlib import Path
from typing import Any

from .trace_tail import last_run_event

_FINAL = {"completed", "completed_unverified", "cancelled", "failed"}
_ID = re.compile(r"run-[0-9a-f]{12}")


def _open(root: Path, directory: str, run_id: str, flags: int) -> int:
    if not _ID.fullmatch(run_id):
        raise ValueError("invalid run id")
    parent = root / directory
    if flags & os.O_CREAT:
        parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    dfd = os.open(parent, os.O_RDONLY | os.O_NOFOLLOW | os.O_DIRECTORY)
    try:
        info = os.fstat(dfd)
        if info.st_uid != os.getuid() or info.st_mode & 0o022:
            raise PermissionError("unsafe recovery directory")
        fd = os.open(run_id + ".json", flags | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600, dir_fd=dfd)
        info = os.fstat(fd)
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid()
                or info.st_mode & 0o022 or info.st_nlink != 1):
            os.close(fd)
            raise PermissionError("unsafe recovery record")
        return fd
    finally:
        os.close(dfd)


def mark_pending(root: Path, run_id: str) -> int | None:
    """An empty receipt locked until completion. A crash releases its lock."""
    try:
        fd = _open(root, "pending", run_id, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
    except (OSError, ValueError):
        return None
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return fd
    except OSError:
        os.close(fd)
        return None


def finish_pending(root: Path, run_id: str, fd: int | None, written: bool) -> None:
    if fd is None:
        return
    try:
        if written and _ID.fullmatch(run_id):
            with contextlib.suppress(OSError):
                dfd = os.open(root / "pending", os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
                try:
                    name = run_id + ".json"
                    current = os.stat(name, dir_fd=dfd, follow_symlinks=False)
                    if os.path.samestat(current, os.fstat(fd)):
                        os.unlink(name, dir_fd=dfd)
                finally:
                    os.close(dfd)
    finally:
        os.close(fd)


def _read_done(root: Path, run_id: str) -> dict[str, Any] | None:
    try:
        with os.fdopen(_open(root, "done", run_id, os.O_RDONLY), "rb") as fh:
            if os.fstat(fh.fileno()).st_size <= 8 * 1024 * 1024:
                data = json.load(fh)
                if (isinstance(data, dict) and data.get("run_id") == run_id
                        and data.get("state") in _FINAL):
                    return data
    except (OSError, ValueError, TypeError, RecursionError):
        pass
    return None


def recover_run(root: Path, trace_path: Path | None, run_id: str) -> dict[str, Any] | None:
    """Never interpret an unknown outcome as a completed or resumable task."""
    if not isinstance(run_id, str) or not _ID.fullmatch(run_id):
        return None
    record = _read_done(root, run_id)
    source = "done"
    if record is None:
        source = "trace"
        event = last_run_event(trace_path, run_id) if trace_path else None
        if event and event.get("kind") == "run" and event.get("state") in tuple(_FINAL):
            record = {k: event[k] for k in (
                "run_id", "agent_id", "provider", "lane", "driver", "model", "state",
                "finish_reason", "verification", "uat", "usage", "cost", "error",
            ) if k in event}
            extra = event.get("extra")
            record["verified"] = isinstance(extra, dict) and extra.get("verified") is True
        else:
            try:
                with os.fdopen(_open(root, "pending", run_id, os.O_RDONLY), "rb") as fh:
                    source = "pending"
                    try:
                        fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
                        state = "interrupted"
                    except BlockingIOError:
                        state = "working"
            except OSError:
                state = "unknown"
            # A writer may publish a terminal file and release its lock
            # between the first read and the pending receipt check.
            record = _read_done(root, run_id)
            if record is not None:
                source = "done"
            elif state == "unknown" and event is None:
                return None
            else:
                record = {"run_id": run_id, "state": state}
    record.update(
        recovered_from=source, resumable=False,
        verified=record.get("state") == "completed" and record.get("verified") is True,
        hint=("Another server owns this run. Wait and check again." if record["state"] == "working"
              else "Read-only recovery. Inspect the worktree and checks before retrying."),
    )
    return record
