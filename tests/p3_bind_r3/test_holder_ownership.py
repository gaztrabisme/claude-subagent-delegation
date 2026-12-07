"""P3-BIND r3: `ensure_gateway` touches only a holder it can prove it owns.

See SPEC.md. Every test runs against `fake_container_r3.py` (labels kept, real inspect shape).
"""

from __future__ import annotations

import threading

import pytest

from subagent.vm import IsolationError

from .conftest import (
    HOLDER,
    LABEL_KEY,
    InspectBarrier,
    destructive_calls,
    fresh,
    holder_run_calls,
    labels_of,
    new_slot,
    seed,
)

CONFLICT = "holder_conflict"


def _container(fake, name):
    return fake.state_json()["containers"].get(name)


# --- 1. the ownership label ------------------------------------------------------------


@pytest.mark.parametrize("slot", [1, 3])
def test_holder_is_created_with_the_ownership_label(backend, fake, worktree, slot):
    vm = new_slot(backend, worktree, slot=slot)
    backend.ensure_gateway(vm)
    (call,) = holder_run_calls(fake, slot)
    assert labels_of(call["argv"]).get(LABEL_KEY) == str(slot)
    held = _container(fake, HOLDER.format(slot))
    assert held["state"] == "running"
    assert held["labels"].get(LABEL_KEY) == str(slot)


def test_each_slot_holder_carries_its_own_slot_in_the_label(backend, fake, worktree):
    for slot in (1, 2):
        backend.ensure_gateway(new_slot(backend, worktree, slot=slot))
    for slot in (1, 2):
        (call,) = holder_run_calls(fake, slot)
        assert labels_of(call["argv"])[LABEL_KEY] == str(slot)


# --- 2. a running holder from a fresh backend ------------------------------------------


def test_fresh_backend_adopts_a_running_owned_holder(backend, fake, worktree):
    vm = new_slot(backend, worktree)
    backend.ensure_gateway(vm)
    name = HOLDER.format(1)
    before = len(fake.calls())
    other = fresh(backend)
    other.ensure_gateway(vm)
    other.ensure_gateway(vm)
    after = fake.calls()[before:]
    assert [c for c in after if c["sub"] == "run"] == [], "an owned running holder is adopted"
    assert [c["argv"] for c in after if c["sub"] in ("kill", "stop", "rm", "delete")] == []
    assert _container(fake, name)["state"] == "running"
    assert list(fake.state_json()["containers"]) == [name]


def test_a_running_labelled_holder_left_by_an_earlier_process_is_adopted(
        backend, fake, worktree):
    vm = new_slot(backend, worktree, slot=2)
    name = seed(fake, 2, state="running", labels={LABEL_KEY: "2"}, image=vm.image_tag)
    backend.ensure_gateway(vm)
    assert holder_run_calls(fake, 2) == []
    assert destructive_calls(fake, name) == []
    assert _container(fake, name)["state"] == "running"


def test_bridge_proxy_on_a_fresh_backend_adopts_the_running_owned_holder(
        backend, fake, worktree, monkeypatch):
    built = []

    class Stub:
        def __init__(self, *a, **k):
            built.append(1)

    monkeypatch.setattr("subagent.vm.BridgeProxy", Stub)
    vm = new_slot(backend, worktree)
    backend.ensure_gateway(vm)
    name = HOLDER.format(1)
    before = len(fake.calls())
    fresh(backend).bridge_proxy(vm, [], max_request_bytes=1000, max_response_bytes=1000,
                                max_requests=5, max_tokens=100)
    after = fake.calls()[before:]
    assert built == [1]
    assert [c for c in after if c["sub"] == "run"] == []
    assert [c for c in after if c["sub"] in ("kill", "stop", "rm", "delete")] == []
    assert _container(fake, name)["state"] == "running"


NOT_OURS = [
    pytest.param(None, id="no-labels-key"),
    pytest.param({}, id="empty-labels"),
    pytest.param({"com.example.app": "web"}, id="other-label"),
    pytest.param({LABEL_KEY: "2"}, id="other-slot"),
    pytest.param({LABEL_KEY: ""}, id="empty-value"),
    pytest.param({LABEL_KEY: "01"}, id="padded-slot"),
    pytest.param({LABEL_KEY: "1 "}, id="trailing-space"),
    pytest.param({"Subagent.Holder": "1"}, id="wrong-case-key"),
    pytest.param({"subagent.holder.x": "1"}, id="longer-key"),
]


@pytest.mark.parametrize("labels", NOT_OURS)
def test_running_container_without_our_label_is_left_alone_and_conflicts(
        backend, fake, worktree, labels):
    vm = new_slot(backend, worktree)
    name = seed(fake, 1, state="running", labels=labels)
    snapshot = dict(_container(fake, name))
    with pytest.raises(IsolationError) as err:
        fresh(backend).ensure_gateway(vm)
    assert err.value.reason == CONFLICT
    assert destructive_calls(fake, name) == []
    assert _container(fake, name) == snapshot, "the foreign container is untouched"
    assert list(fake.state_json()["containers"]) == [name]


def test_running_foreign_container_conflicts_on_the_same_backend_object_too(
        backend, fake, worktree):
    """The backend that will later own the slot has no claim on a container it did not make."""
    vm = new_slot(backend, worktree)
    name = seed(fake, 1, state="running", labels=None)
    with pytest.raises(IsolationError) as err:
        backend.ensure_gateway(vm)
    assert err.value.reason == CONFLICT
    assert destructive_calls(fake, name) == []
    assert _container(fake, name)["state"] == "running"


def test_bridge_proxy_builds_nothing_on_a_holder_conflict(
        backend, fake, worktree, monkeypatch):
    built = []

    class Stub:
        def __init__(self, *a, **k):
            built.append(1)

    monkeypatch.setattr("subagent.vm.BridgeProxy", Stub)
    vm = new_slot(backend, worktree)
    name = seed(fake, 1, state="running", labels=None)
    with pytest.raises(IsolationError) as err:
        fresh(backend).bridge_proxy(vm, [], max_request_bytes=1000, max_response_bytes=1000,
                                    max_requests=5, max_tokens=100)
    assert err.value.reason == CONFLICT
    assert built == []
    assert destructive_calls(fake, name) == []
    assert _container(fake, name)["state"] == "running"


def test_conflict_can_be_retried_once_the_operator_clears_the_name(backend, fake, worktree):
    vm = new_slot(backend, worktree)
    name = seed(fake, 1, state="running", labels=None)
    other = fresh(backend)
    with pytest.raises(IsolationError):
        other.ensure_gateway(vm)
    data = fake.state_json()
    data["containers"].pop(name)
    fake.save_state(data)
    other.ensure_gateway(vm)
    held = _container(fake, name)
    assert held["state"] == "running"
    assert held["labels"].get(LABEL_KEY) == "1"


# --- 3. the failure path removes only what this call created ----------------------------


def test_container_appearing_between_check_and_run_is_not_removed(
        backend, fake, worktree, monkeypatch):
    """Another process takes the name after the pre-check: `run -d` fails on the name, and the
    cleanup must not remove the container this call did not create."""
    vm = new_slot(backend, worktree)
    name = HOLDER.format(1)
    real = backend._run_cli

    def racing(argv, **kw):
        argv = list(argv)
        if argv[:1] == ["run"] and name in argv and _container(fake, name) is None:
            seed(fake, 1, state="running", labels=None)
        return real(argv, **kw)

    monkeypatch.setattr(backend, "_run_cli", racing)
    with pytest.raises(IsolationError) as err:
        backend.ensure_gateway(vm)
    assert err.value.reason in (CONFLICT, "holder_failed")
    held = _container(fake, name)
    assert held is not None and held["state"] == "running"
    assert held["image"] == "someone/else:latest"
    assert destructive_calls(fake, name) == []


def test_failed_run_on_an_empty_slot_leaves_nothing_and_removes_nothing_foreign(
        backend, fake, worktree):
    """A run that fails before start (nothing created) still ends in holder_failed with no
    holder left behind; a foreign container on another slot is not touched."""
    new_slot(backend, worktree, slot=2)
    foreign = seed(fake, 2, state="running", labels=None)
    vm = new_slot(backend, worktree, slot=1)
    fake.scenario(run_error_before_start=True)
    with pytest.raises(IsolationError) as err:
        backend.ensure_gateway(vm)
    assert err.value.reason == "holder_failed"
    assert _container(fake, HOLDER.format(1)) is None
    assert _container(fake, foreign)["state"] == "running"
    assert destructive_calls(fake, foreign) == []


@pytest.mark.parametrize("two_objects", [False, True], ids=["same-object", "two-objects"])
def test_concurrent_ensure_gateway_calls_never_remove_each_others_holder(
        backend, fake, worktree, monkeypatch, two_objects):
    """Finding 3: both callers read the pre-state before either acts. Both must return, one
    running labelled holder must remain, and nothing may remove it once it was run."""
    vm = new_slot(backend, worktree)
    name = HOLDER.format(1)
    callers = [backend, fresh(backend) if two_objects else backend]
    gate = InspectBarrier(2, name)
    for b in {id(b): b for b in callers}.values():
        gate.wrap(b, monkeypatch)
    errors: list[BaseException] = []

    def go(b):
        try:
            b.ensure_gateway(vm)
        except BaseException as exc:  # noqa: BLE001 - reported below
            errors.append(exc)

    threads = [threading.Thread(target=go, args=(b,)) for b in callers]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=60)
    assert not any(t.is_alive() for t in threads)
    assert errors == [], f"both callers must succeed: {errors!r}"
    held = _container(fake, name)
    assert held is not None and held["state"] == "running"
    assert held["labels"].get(LABEL_KEY) == "1"
    calls = fake.calls()
    first_run = next(i for i, c in enumerate(calls)
                     if c["sub"] == "run" and c["parsed"]["other"].get("name") == name)
    late = [c["argv"] for c in calls[first_run:]
            if c["sub"] in ("kill", "stop", "rm", "delete") and name in c["argv"]]
    assert late == [], "a holder another caller ran was removed"


# --- 4. a holder that is not running ----------------------------------------------------


def test_stopped_owned_holder_is_replaced_by_a_fresh_backend(backend, fake, worktree):
    vm = new_slot(backend, worktree)
    name = seed(fake, 1, state="stopped", labels={LABEL_KEY: "1"}, image=vm.image_tag)
    fresh(backend).ensure_gateway(vm)
    assert len(holder_run_calls(fake, 1)) == 1
    held = _container(fake, name)
    assert held["state"] == "running"
    assert held["labels"].get(LABEL_KEY) == "1"
    assert held["readOnly"] is True, "the replacement is the hardened holder of this code"
    assert list(fake.state_json()["containers"]) == [name]


def test_holder_this_tool_made_is_replaced_after_it_stops(backend, fake, worktree):
    vm = new_slot(backend, worktree)
    backend.ensure_gateway(vm)
    name = HOLDER.format(1)
    data = fake.state_json()
    data["containers"][name]["state"] = "stopped"
    fake.save_state(data)
    fresh(backend).ensure_gateway(vm)
    assert len(holder_run_calls(fake, 1)) == 2
    assert _container(fake, name)["state"] == "running"


@pytest.mark.parametrize("labels", NOT_OURS)
@pytest.mark.parametrize("state", ["stopped", "created"])
def test_not_running_container_without_our_label_is_refused_not_removed(
        backend, fake, worktree, labels, state):
    """SPEC decision: a not-running same-name container that is not provably ours is not
    removed; ensure_gateway raises holder_conflict and leaves it exactly as it was."""
    vm = new_slot(backend, worktree)
    name = seed(fake, 1, state=state, labels=labels)
    snapshot = dict(_container(fake, name))
    with pytest.raises(IsolationError) as err:
        fresh(backend).ensure_gateway(vm)
    assert err.value.reason == CONFLICT
    assert destructive_calls(fake, name) == []
    assert _container(fake, name) == snapshot


# --- 5. destroy is unchanged --------------------------------------------------------------


def test_destroy_from_a_fresh_backend_still_removes_the_owned_holder(backend, fake, worktree):
    vm = new_slot(backend, worktree)
    backend.ensure_gateway(vm)
    report = fresh(backend).destroy(vm)
    assert HOLDER.format(1) in report.removed
    assert report.failed == {}
    assert fake.resources() == {"networks": [], "volumes": [], "containers": []}


def test_destroy_after_adoption_removes_the_holder(backend, fake, worktree):
    vm = new_slot(backend, worktree)
    backend.ensure_gateway(vm)
    other = fresh(backend)
    other.ensure_gateway(vm)
    report = other.destroy(vm)
    assert HOLDER.format(1) in report.removed
    assert fake.resources() == {"networks": [], "volumes": [], "containers": []}
