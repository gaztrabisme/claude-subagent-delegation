"""Store opening is safe when many threads and processes open one fresh file at once (D7)."""

from __future__ import annotations

import multiprocessing
import os
import sqlite3
import stat
from pathlib import Path

from subagent.graph.store import MIGRATIONS, Store

from ._openers import open_round, worker

PROCESSES = 4
THREADS = 6
ROUNDS = 30


def mode(path: Path) -> int:
    return stat.S_IMODE(os.stat(path).st_mode)


def check_store(path: Path) -> None:
    store = Store(path)
    assert store.schema_version == max(MIGRATIONS)
    conn = sqlite3.connect(str(path))
    try:
        assert conn.execute("PRAGMA journal_mode").fetchone()[0].lower() == "wal"
    finally:
        conn.close()
    assert mode(path) == 0o600
    assert mode(path.parent) == 0o700
    for suffix in ("-wal", "-shm"):
        side = Path(f"{path}{suffix}")
        if side.exists():
            assert mode(side) == 0o600, side


def test_many_threads_open_one_fresh_file(tmp_path):
    failures = []
    for n in range(ROUNDS):
        path = tmp_path / f"t{n}" / "graph.sqlite3"
        failures += open_round(str(path), 12)
        check_store(path)
    assert failures == [], failures[:3]


def test_several_processes_with_threads_open_one_fresh_file(tmp_path):
    ctx = multiprocessing.get_context("spawn")
    paths = [str(tmp_path / f"p{n}" / "graph.sqlite3") for n in range(ROUNDS)]
    barrier = ctx.Barrier(PROCESSES)
    results = ctx.Queue()
    procs = [ctx.Process(target=worker, args=(paths, THREADS, barrier, results))
             for _ in range(PROCESSES)]
    for proc in procs:
        proc.start()
    collected = [results.get(timeout=120) for _ in procs]
    for proc in procs:
        proc.join(timeout=30)
        assert proc.exitcode == 0, proc.exitcode
    errors = [e for out in collected for round_errors in out for e in round_errors]
    assert errors == [], f"{len(errors)} failed opens, first: {errors[:2]}"
    for path in paths:
        check_store(Path(path))
