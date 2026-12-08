"""P3-BIND r4: adoption leaves no ownership record; a `run -d` that raises is reconciled.

See SPEC.md. Runs on the r3 fake CLI (labels kept, real inspect shape).
"""

from __future__ import annotations

import pytest

from subagent.vm import IsolationError

from .conftest import (
    HOLDER,
    LABEL_KEY,
    container,
    destructive_calls,
    fresh,
    holder_run_calls,
    new_slot,
    raising,
    replace_with,
    seed,
)

CONFLICT = "holder_conflict"
FAILED = "holder_failed"

FOREIGN = [
    pytest.param("stopped", None, id="stopped-unlabelled"),
    pytest.param("created", None, id="created-unlabelled"),
    pytest.param("stopped", {LABEL_KEY: "2"}, id="stopped-other-slot"),
    pytest.param("created", {"com.example.app": "x"}, id="created-other-label"),
    pytest.param("running", None, id="running-unlabelled"),
    pytest.param("running", {LABEL_KEY: "01"}, id="running-padded-slot"),
]


def _expect_conflict_untouched(be, vm, fake, name):
    snapshot = dict(container(fake, name))
    before = len(destructive_calls(fake, name))
    with pytest.raises(IsolationError) as err:
        be.ensure_gateway(vm)
    assert err.value.reason == CONFLICT
    assert len(destructive_calls(fake, name)) == before, "a container not ours was removed"
    assert container(fake, name) == snapshot, "a container not ours was changed"


# --- finding 1: an adopted holder leaves no record that later counts as ownership ---------


@pytest.mark.parametrize(("state", "labels"), FOREIGN)
def test_after_precheck_adoption_a_replaced_unowned_container_is_refused(
        backend, fake, worktree, state, labels):
    vm = new_slot(backend, worktree)
    name = seed(fake, 1, state="running", labels={LABEL_KEY: "1"}, image=vm.image_tag)
    b = fresh(backend)
    b.ensure_gateway(vm)  # adopts the labelled running holder
    assert holder_run_calls(fake, 1) == []
    replace_with(fake, 1, state=state, labels=labels)
    _expect_conflict_untouched(b, vm, fake, name)


@pytest.mark.parametrize(("state", "labels"), FOREIGN)
def test_after_run_conflict_adoption_a_replaced_unowned_container_is_refused(
        backend, fake, worktree, on_holder_run, state, labels):
    """Adoption through the `run -d` name-conflict branch: the pre-check sees nothing, a
    labelled running holder appears before the run, the run fails on the name, the call adopts."""
    vm = new_slot(backend, worktree)
    name = HOLDER.format(1)
    b = fresh(backend)

    def racer(real, argv, kw):
        if container(fake, name) is None:
            seed(fake, 1, state="running", labels={LABEL_KEY: "1"}, image=vm.image_tag)
        return real(argv, **kw)

    on_holder_run(b, 1, racer)
    b.ensure_gateway(vm)
    assert container(fake, name)["image"] == vm.image_tag
    assert destructive_calls(fake, name) == []
    replace_with(fake, 1, state=state, labels=labels)
    _expect_conflict_untouched(b, vm, fake, name)


@pytest.mark.parametrize(("state", "labels"), FOREIGN)
def test_after_adoption_on_a_raised_run_a_replaced_unowned_container_is_refused(
        backend, fake, worktree, on_holder_run, state, labels):
    """Adoption through the reconciliation of a `run -d` that raised after creating the
    holder (finding 3 path) must not leave a record either."""
    vm = new_slot(backend, worktree)
    name = HOLDER.format(1)
    b = fresh(backend)
    on_holder_run(b, 1, raising("timeout", create=True))
    b.ensure_gateway(vm)
    replace_with(fake, 1, state=state, labels=labels)
    _expect_conflict_untouched(b, vm, fake, name)


def test_after_adoption_a_stopped_labelled_holder_is_still_replaced(backend, fake, worktree):
    vm = new_slot(backend, worktree)
    name = seed(fake, 1, state="running", labels={LABEL_KEY: "1"}, image=vm.image_tag)
    b = fresh(backend)
    b.ensure_gateway(vm)
    replace_with(fake, 1, state="stopped", labels={LABEL_KEY: "1"})
    b.ensure_gateway(vm)
    assert len(holder_run_calls(fake, 1)) == 1
    held = container(fake, name)
    assert held["state"] == "running"
    assert held["labels"].get(LABEL_KEY) == "1"
    assert held["readOnly"] is True


def test_adopting_object_still_adopts_on_every_call(backend, fake, worktree):
    vm = new_slot(backend, worktree)
    name = seed(fake, 1, state="running", labels={LABEL_KEY: "1"}, image=vm.image_tag)
    b = fresh(backend)
    for _ in range(3):
        b.ensure_gateway(vm)
    assert holder_run_calls(fake, 1) == []
    assert destructive_calls(fake, name) == []
    assert container(fake, name)["state"] == "running"


# --- finding 3: a `run -d` that raises is reconciled ---------------------------------------


@pytest.mark.parametrize("reason", ["timeout", "cli_failed"])
def test_raised_run_with_nothing_created_ends_in_holder_failed(
        backend, fake, worktree, on_holder_run, reason):
    vm = new_slot(backend, worktree)
    on_holder_run(backend, 1, raising(reason))
    with pytest.raises(IsolationError) as err:
        backend.ensure_gateway(vm)
    assert err.value.reason == FAILED
    assert fake.state_json()["containers"] == {}


def test_raised_run_can_be_retried(backend, fake, worktree, on_holder_run):
    vm = new_slot(backend, worktree)
    calls = []

    def first_fails(real, argv, kw):
        calls.append(1)
        if len(calls) == 1:
            raise IsolationError("timeout", "simulated")
        return real(argv, **kw)

    on_holder_run(backend, 1, first_fails)
    with pytest.raises(IsolationError) as err:
        backend.ensure_gateway(vm)
    assert err.value.reason == FAILED
    backend.ensure_gateway(vm)
    held = container(fake, HOLDER.format(1))
    assert held["state"] == "running" and held["labels"].get(LABEL_KEY) == "1"


@pytest.mark.parametrize("reason", ["timeout", "cli_failed"])
def test_raised_run_after_the_holder_started_adopts_it(
        backend, fake, worktree, on_holder_run, reason):
    """The CLI made and started the labelled holder, then the call raised: the gateway exists,
    so the call adopts it and returns; nothing is removed and no second holder is run."""
    vm = new_slot(backend, worktree)
    name = HOLDER.format(1)
    on_holder_run(backend, 1, raising(reason, create=True))
    backend.ensure_gateway(vm)
    held = container(fake, name)
    assert held is not None and held["state"] == "running"
    assert held["labels"].get(LABEL_KEY) == "1"
    assert list(fake.state_json()["containers"]) == [name]
    assert len(holder_run_calls(fake, 1)) == 1
    assert destructive_calls(fake, name) == []


@pytest.mark.parametrize("reason", ["timeout", "cli_failed"])
def test_raised_run_leaving_a_labelled_holder_not_running_removes_it(
        backend, fake, worktree, on_holder_run, reason):
    """The CLI made the labelled holder but it is not running when the call raised: the call
    leaves no holder behind and raises holder_failed."""
    vm = new_slot(backend, worktree)
    name = HOLDER.format(1)

    def stop_it():
        data = fake.state_json()
        data["containers"][name]["state"] = "stopped"
        fake.save_state(data)

    on_holder_run(backend, 1, raising(reason, create=True, then=stop_it))
    with pytest.raises(IsolationError) as err:
        backend.ensure_gateway(vm)
    assert err.value.reason == FAILED
    assert container(fake, name) is None


@pytest.mark.parametrize("reason", ["timeout", "cli_failed"])
@pytest.mark.parametrize("state", ["running", "stopped", "created"])
def test_raised_run_with_a_foreign_container_in_place_conflicts_untouched(
        backend, fake, worktree, on_holder_run, reason, state):
    """Another process took the name; this call's run raised without creating anything. The
    container is not ours: holder_conflict, and it stays exactly as it was."""
    vm = new_slot(backend, worktree)
    name = HOLDER.format(1)

    def take_name():
        seed(fake, 1, state=state, labels=None)

    on_holder_run(backend, 1, raising(reason, then=take_name))
    with pytest.raises(IsolationError) as err:
        backend.ensure_gateway(vm)
    assert err.value.reason == CONFLICT
    held = container(fake, name)
    assert held is not None and held["state"] == state
    assert held["image"] == "someone/else:latest"
    assert destructive_calls(fake, name) == []


def test_bridge_proxy_builds_nothing_when_the_run_raises(
        backend, fake, worktree, on_holder_run, monkeypatch):
    built = []

    class Stub:
        def __init__(self, *a, **k):
            built.append(1)

    monkeypatch.setattr("subagent.vm.BridgeProxy", Stub)
    vm = new_slot(backend, worktree)
    on_holder_run(backend, 1, raising("timeout"))
    with pytest.raises(IsolationError) as err:
        backend.bridge_proxy(vm, [], max_request_bytes=1000, max_response_bytes=1000,
                             max_requests=5, max_tokens=100)
    assert err.value.reason == FAILED
    assert built == []
