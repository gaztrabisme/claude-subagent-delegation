"""Spawned-process side of the concurrent-open stress (importable, picklable)."""

from __future__ import annotations

import threading
import traceback


def open_round(path: str, threads: int, barrier: threading.Barrier | None = None) -> list[str]:
    """Open Store(path) from `threads` threads at once; the errors, as strings."""
    from subagent.graph.store import Store

    gate = threading.Barrier(threads)
    errors: list[str] = []
    lock = threading.Lock()

    def one() -> None:
        try:
            gate.wait(timeout=30)
            Store(path)
        except BaseException as exc:  # noqa: BLE001
            with lock:
                errors.append(f"{type(exc).__name__}: {exc}\n{traceback.format_exc()[-300:]}")

    pool = [threading.Thread(target=one) for _ in range(threads)]
    for thread in pool:
        thread.start()
    for thread in pool:
        thread.join(timeout=60)
    return errors


def worker(paths: list[str], threads: int, round_barrier, results) -> None:
    out: list[list[str]] = []
    for path in paths:
        round_barrier.wait(timeout=60)
        out.append(open_round(path, threads))
    results.put(out)
