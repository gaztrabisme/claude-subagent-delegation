"""Bounded, read-only recovery from a trusted JSONL trace."""

import json
import os
import stat
from pathlib import Path


def last_run_event(path: Path, run_id: str, *, limit: int = 4 * 1024 * 1024) -> dict | None:
    if type(limit) is not int or limit < 1:
        return None
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, "rb") as fh:
            st = os.fstat(fd)
            if (not stat.S_ISREG(st.st_mode) or st.st_uid != os.getuid()
                    or st.st_mode & 0o022 or st.st_nlink != 1):
                return None
            start = max(0, st.st_size - limit)
            fh.seek(start)
            lines = fh.read(limit).split(b"\n")[int(start > 0):-1]
    except (OSError, ValueError, OverflowError):
        return None
    partial = None
    for line in reversed(lines):
        try:
            record = json.loads(line.decode("utf-8"))
        except (ValueError, RecursionError):
            continue
        if not isinstance(record, dict) or record.get("run_id") != run_id:
            continue
        if record.get("kind") == "run":
            return record
        if partial is None and record.get("kind") in ("hop", "turn"):
            partial = record
    return partial
