"""Fixtures for the P3-BIND r3 tests: the P3-BIND fixtures, with the `container` on PATH
replaced by `fake_container_r3.py` (labels kept, real `inspect` shape)."""

from __future__ import annotations

import contextlib
import sys
import threading
from pathlib import Path
from typing import Any

import pytest

from tests.p3_bind.conftest import (  # noqa: F401
    GOOD,
    TAG,
    TOKEN,
    backend,
    cfg,
    decoy,
    fake,
    flag,
    holder_runs,
    lock_file,
    make_backend,
    make_cfg,
    new_slot,
    worktree,
)

R3_FAKE = Path(__file__).resolve().parent / "fake_container_r3.py"
HOLDER = "subagent-hold-{}"
LABEL_KEY = "subagent.holder"
DESTRUCTIVE = ("kill", "stop", "rm", "delete")


@pytest.fixture(autouse=True)
def r3_cli(fake):  # noqa: F811
    """Point the `container` wrapper of the shared fixture at the r3 fake."""
    wrapper = fake.bin / "container"
    wrapper.write_text(
        f"#!/bin/sh\nFAKE_CONTAINER_STATE={fake.state} exec {sys.executable} {R3_FAKE} \"$@\"\n")
    return fake


def fresh(backend):  # noqa: F811
    """A second backend object on the same config: no in-memory record of any holder,
    as after a restart or in another process."""
    from subagent.vm import AppleContainerBackend

    return AppleContainerBackend(backend.config)


def labels_of(argv: list[str]) -> dict[str, str]:
    """Every label of a `run` argv (`--label k=v`, `-l k=v`, `--label=k=v`)."""
    out: dict[str, str] = {}
    for i, arg in enumerate(argv):
        value = None
        if arg in ("--label", "-l") and i + 1 < len(argv):
            value = argv[i + 1]
        elif arg.startswith("--label="):
            value = arg.split("=", 1)[1]
        if value is not None:
            key, _, val = value.partition("=")
            out[key] = val
    return out


def seed(fake, slot: int, *, state: str, labels: dict[str, str] | None,  # noqa: F811
         image: str = "someone/else:latest", network: str | None = None) -> str:
    """Put a container named like the slot holder into the fake, as if another process or
    an operator had made it before this call."""
    name = HOLDER.format(slot)
    data = fake.state_json()
    cont: dict[str, Any] = {
        "image": image, "network": network or f"subagent-net-{slot}", "volumes": [],
        "rm": False, "state": state, "env": [], "user": None, "readOnly": False,
        "capDrop": [], "capAdd": [], "command": ["sleep", "999999"],
    }
    if labels is not None:
        cont["labels"] = labels
    data["containers"][name] = cont
    fake.save_state(data)
    return name


def destructive_calls(fake, name: str) -> list[list[str]]:  # noqa: F811
    """Every kill/stop/rm/delete call that names `name`."""
    return [c["argv"] for c in fake.subs(*DESTRUCTIVE) if name in c["argv"]]


def holder_run_calls(fake, slot: int) -> list[dict[str, Any]]:  # noqa: F811
    name = HOLDER.format(slot)
    return [c for c in fake.runs() if c["parsed"]["other"].get("name") == name]


class InspectBarrier:
    """Wraps `_run_cli` on one or more backend objects so that the first `inspect` of the
    holder in each of `parties` threads waits until all of them have reached it (or a short
    timeout passes). This makes both callers read the pre-state before either acts, which
    is the race in REVIEW-P3BIND-R2 finding 3. A serialising lock in the code under test
    simply makes the barrier time out; the test then still passes."""

    def __init__(self, parties: int, holder: str, timeout: float = 3.0) -> None:
        self.barrier = threading.Barrier(parties, timeout=timeout)
        self.holder = holder
        self.seen: set[int] = set()
        self.lock = threading.Lock()

    def wrap(self, backend, monkeypatch) -> None:  # noqa: F811
        real = backend._run_cli

        def call(argv, **kw):
            argv = list(argv)
            if argv[:1] == ["inspect"] and argv[-1] == self.holder:
                me = threading.get_ident()
                with self.lock:
                    first = me not in self.seen
                    self.seen.add(me)
                if first:
                    with contextlib.suppress(threading.BrokenBarrierError):
                        self.barrier.wait()
            return real(argv, **kw)

        monkeypatch.setattr(backend, "_run_cli", call)
