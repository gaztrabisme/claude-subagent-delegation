"""Fixtures for the P3-BIND r4 tests: the r3 fixtures (r3 fake CLI with labels and the real
`inspect` shape, autouse) plus a hook on the holder `run -d` call."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import pytest

from subagent.vm import IsolationError
from tests.p3_bind_r3.conftest import (  # noqa: F401
    GOOD,
    HOLDER,
    LABEL_KEY,
    TAG,
    TOKEN,
    backend,
    cfg,
    decoy,
    destructive_calls,
    fake,
    flag,
    fresh,
    holder_run_calls,
    lock_file,
    make_backend,
    make_cfg,
    new_slot,
    r3_cli,
    seed,
    worktree,
)


def container(fake, name: str) -> dict[str, Any] | None:  # noqa: F811
    return fake.state_json()["containers"].get(name)


def replace_with(fake, slot: int, *, state: str, labels: dict[str, str] | None) -> str:  # noqa: F811
    """Swap whatever holds the holder name for a different container (an operator or another
    process removed the old one and made its own)."""
    data = fake.state_json()
    data["containers"].pop(HOLDER.format(slot), None)
    fake.save_state(data)
    return seed(fake, slot, state=state, labels=labels)


@pytest.fixture
def on_holder_run(monkeypatch):
    """Install `hook(real, argv, kw)` in place of the holder's `run` CLI call on a backend
    object; every other CLI call goes to the real fake."""
    def install(be, slot: int, hook: Callable[..., Any]) -> None:
        real = be._run_cli
        name = HOLDER.format(slot)

        def call(argv, **kw):
            argv = list(argv)
            if argv[:1] == ["run"] and name in argv:
                return hook(real, argv, kw)
            return real(argv, **kw)

        monkeypatch.setattr(be, "_run_cli", call)
    return install


def raising(reason: str, *, create: bool = False, then: Callable[[], None] | None = None):
    """A holder-run hook that raises IsolationError(reason), as `_run_cli` does on a timeout
    or when the CLI cannot be started. With `create`, the fake CLI ran first (the container
    was made before the error); `then` runs after that, before the raise."""
    def hook(real, argv, kw):
        if create:
            real(argv, **kw)
        if then is not None:
            then()
        raise IsolationError(reason, "simulated")
    return hook
