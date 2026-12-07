"""`ensure_gateway` reads the real `container inspect` status shape (`status.state`)."""

from __future__ import annotations

import pytest

from subagent.vm import IsolationError

from .conftest import (
    HOLDER,
    REAL_RUNNING,
    REAL_STOPPED,
    holder_runs,
    new_slot,
    with_state,
    with_status,
    without_state,
    without_status,
)

NOT_RUNNING = [
    pytest.param(REAL_STOPPED, id="stopped"),
    pytest.param(with_state("paused"), id="paused"),
    pytest.param(with_state("stopping"), id="stopping"),
    pytest.param(with_state("Running"), id="wrong-case"),
    pytest.param(with_state(""), id="empty-state"),
    pytest.param(with_state(None), id="null-state"),
    pytest.param(with_state(1), id="numeric-state"),
    pytest.param(with_state(["running"]), id="list-state"),
    pytest.param(without_state(), id="missing-state"),
    pytest.param(with_status("stopped"), id="string-status-stopped"),
    pytest.param(with_status(["running"]), id="list-status"),
    pytest.param(with_status(None), id="null-status"),
    pytest.param(with_status(True), id="bool-status"),
    pytest.param(without_status(), id="missing-status"),
    pytest.param(b"not json at all", id="unparsable"),
    pytest.param(b"", id="empty-output"),
    pytest.param([], id="empty-list"),
    pytest.param([None], id="null-row"),
    pytest.param([[]], id="list-row"),
]


def test_real_shape_running_holder_counts_as_running(backend, fake, worktree, script):
    vm = new_slot(backend, worktree)
    s = script(REAL_RUNNING, forever=True)
    backend.ensure_gateway(vm)
    assert len(holder_runs(fake)) == 1
    assert s.calls >= 1
    assert HOLDER.format(1) in fake.state_json()["containers"]


def test_real_shape_ensure_gateway_is_idempotent(backend, fake, worktree, script):
    vm = new_slot(backend, worktree)
    script(REAL_RUNNING, forever=True)
    backend.ensure_gateway(vm)
    backend.ensure_gateway(vm)
    backend.ensure_gateway(vm)
    assert len(holder_runs(fake)) == 1


def test_real_shape_running_precheck_starts_nothing(backend, fake, worktree, script):
    """A holder the CLI reports as running (real shape) is not replaced."""
    vm = new_slot(backend, worktree)
    backend.ensure_gateway(vm)
    assert len(holder_runs(fake)) == 1
    script(REAL_RUNNING, forever=True)
    backend.ensure_gateway(vm)
    assert len(holder_runs(fake)) == 1


def test_real_shape_stopped_holder_is_replaced_and_rerun(backend, fake, worktree, script):
    vm = new_slot(backend, worktree)
    backend.ensure_gateway(vm)
    # pre-check sees the real stopped shape, the post-start check sees the real running shape
    script(REAL_STOPPED, REAL_RUNNING, forever=False)
    backend.ensure_gateway(vm)
    assert len(holder_runs(fake)) == 2
    assert list(fake.state_json()["containers"]) == [HOLDER.format(1)]


def test_legacy_string_status_running_is_still_accepted(backend, fake, worktree):
    """tests/p3_bind drive the fake CLI, which prints `"status": "running"` (a string). That
    form stays accepted so those locked tests keep passing; the real object form is primary."""
    vm = new_slot(backend, worktree)
    backend.ensure_gateway(vm)
    backend.ensure_gateway(vm)
    assert len(holder_runs(fake)) == 1


@pytest.mark.parametrize("payload", NOT_RUNNING)
def test_anything_but_state_running_is_not_running_and_fails_closed(
        backend, fake, worktree, script, payload):
    """Every reading other than status.state == "running" counts as not running; a holder that
    never reads as running ends in holder_failed with nothing left behind (fail-closed)."""
    vm = new_slot(backend, worktree)
    script(payload, forever=True)
    with pytest.raises(IsolationError) as err:
        backend.ensure_gateway(vm)
    assert err.value.reason == "holder_failed"
    assert fake.state_json()["containers"] == {}


@pytest.mark.parametrize("payload", NOT_RUNNING)
def test_not_running_precheck_reruns_the_holder(backend, fake, worktree, script, payload):
    """A pre-check that reads not-running leads to a (re)run; a following real running reading
    makes ensure_gateway succeed with exactly the new holder."""
    vm = new_slot(backend, worktree)
    script(payload, REAL_RUNNING, forever=False)
    backend.ensure_gateway(vm)
    assert len(holder_runs(fake)) == 1
    assert list(fake.state_json()["containers"]) == [HOLDER.format(1)]


def test_bridge_proxy_with_real_shape_running_holder_builds_proxy(
        backend, fake, worktree, script, monkeypatch):
    """The path the real run takes: bridge_proxy -> ensure_gateway, with the real inspect shape."""
    built = []

    class Stub:
        def __init__(self, *a, **k):
            built.append(1)

    monkeypatch.setattr("subagent.vm.BridgeProxy", Stub)
    vm = new_slot(backend, worktree)
    script(REAL_RUNNING, forever=True)
    backend.bridge_proxy(vm, [], max_request_bytes=1000, max_response_bytes=1000,
                         max_requests=5, max_tokens=100)
    assert built == [1]
    assert len(holder_runs(fake)) == 1
