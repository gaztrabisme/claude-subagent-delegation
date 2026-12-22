"""Offline tests for the generic queue. No model, repository, or container access."""

import asyncio

import pytest
from schedule import schedule


def test_rotation_stops_on_acceptance_and_never_repeats_a_completed_job():
    history = []
    active = set()

    async def execute(attempt):
        assert attempt.provider not in active
        active.add(attempt.provider)
        history.append(attempt)
        await asyncio.sleep(0)
        active.remove(attempt.provider)
        return attempt.job == 1 or (attempt.job == 3 and attempt.number == 2)

    answers = asyncio.run(schedule([1, 2, 3], ["ds", "local", "ds", "third"], execute, gap=0))
    assert answers == {1: True, 2: False, 3: True}
    assert [a.provider for a in history if a.job == 1] == ["ds"]
    assert [a.provider for a in history if a.job == 2] == ["local", "third", "ds"]
    assert [a.provider for a in history if a.job == 3] == ["ds", "local"]


def test_unexpected_errors_do_not_retry():
    count = 0

    async def execute(_):
        nonlocal count
        count += 1
        raise RuntimeError("operator review")

    with pytest.raises(RuntimeError, match="operator review"):
        asyncio.run(schedule([1], ["test"], execute, gap=0))
    assert count == 1


@pytest.mark.parametrize(
    ("jobs", "lanes", "tries", "gap"),
    [
        ([1, 1], ["a"], 3, 0),
        ([1], [], 1, 1),
        ([2], ["a"], 0, 1),
        ([1], ["a"], 1, -1),
    ],
)
def test_rejects_bad_arguments(jobs, lanes, tries, gap):
    async def never(_):
        raise AssertionError

    with pytest.raises(ValueError):
        asyncio.run(schedule(jobs, lanes, never, max_attempts=tries, gap=gap))
