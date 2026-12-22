"""Bounded application-side job scheduling, independent of any specific MCP server."""

from __future__ import annotations

import asyncio
import time
from collections import deque
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass


@dataclass(frozen=True)
class Attempt:
    job: int
    number: int
    provider: str


async def schedule(
    jobs: Sequence[int],
    pattern: Sequence[str],
    execute: Callable[[Attempt], Awaitable[bool]],
    *,
    max_attempts: int = 3,
    gap: float = 10,
) -> dict[int, bool]:
    """Each job gets one provider at a time. Each provider gets one job at a time.

    Return True from execute only for a fully accepted result. The callback owns
    the workspace, durable logging, provider deadline and any custom validation.
    Automatic retries take the next distinct provider in first-appearance order.
    Unexpected callback exceptions halt the run instead of retrying blindly.
    """
    lanes = list(dict.fromkeys(pattern))
    if not lanes or len(set(jobs)) != len(jobs) or max_attempts < 1 or gap < 0:
        raise ValueError("Expected unique jobs, providers, positive budget and nonnegative gap")
    queue = deque(Attempt(job, 1, pattern[i % len(pattern)]) for i, job in enumerate(jobs))
    busy = {}
    completed = {}
    next_start = 0.0
    while queue or busy:
        for task in [t for t in busy if t.done()]:
            attempt = busy.pop(task)
            ok = task.result()
            if ok or attempt.number == max_attempts:
                completed[attempt.job] = ok
            else:
                lane = lanes[(lanes.index(attempt.provider) + 1) % len(lanes)]
                queue.append(Attempt(attempt.job, attempt.number + 1, lane))
        active = {a.provider for a in busy.values()}
        item = next((a for a in queue if a.provider not in active), None)
        if item:
            delay = next_start - time.monotonic()
            if delay > 0:
                await asyncio.sleep(delay)
                continue
            queue.remove(item)
            busy[asyncio.create_task(execute(item))] = item
            next_start = time.monotonic() + gap
        elif busy:
            await asyncio.wait(busy, return_when=asyncio.FIRST_COMPLETED)
    return completed
