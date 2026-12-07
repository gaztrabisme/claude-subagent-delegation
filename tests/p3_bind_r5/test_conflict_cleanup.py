"""P3-BIND r5 item 1 (and 4c's cleanup side): a holder that ensure_gateway refused is not
removed by destroy() or by the run's cleanup; the slot's network and volume still are."""

from __future__ import annotations

import pytest

from subagent.runs import FAILED, Registry
from subagent.telemetry.trace import Trace
from subagent.vm import IsolationError
from tests.p3_driver.conftest import wait

from .conftest import (
    EMPTY,
    FOREIGN_IMAGE,
    HOLDER,
    LABEL_KEY,
    LANE,
    TOKEN,
    container,
    fresh,
    holder_run_calls,
    inspect_error,
    new_slot,
    other_calls_for,
    raising,
    seed_foreign,
)

NAME = HOLDER.format(1)

FOREIGN = [
    pytest.param("running", None, id="running-unlabelled"),
    pytest.param("stopped", None, id="stopped-unlabelled"),
    pytest.param("created", {"com.example.app": "x"}, id="created-other-label"),
    pytest.param("running", {LABEL_KEY: "2"}, id="running-other-slot"),
]


def _slot_cleaned(fake):
    res = fake.resources()
    assert res["networks"] == [] and res["volumes"] == [], res
    assert res["containers"] == [NAME], res


def _go(tmp_path, settings, worktree):
    reg = Registry(settings, start_reaper=False, trace=Trace(tmp_path / "trace.jsonl"))
    try:
        agent = reg.create_agent("p3bind-r5", worktree, provider=LANE)
        return wait(agent.delegate("do it", "test -f src/new.py"))
    finally:
        reg.shutdown()


# --- through runs.py -------------------------------------------------------------------------


@pytest.mark.parametrize(("state", "labels"), FOREIGN)
def test_run_cleanup_leaves_the_foreign_holder_and_cleans_the_slot(
        make_lane_settings, lane_env, tmp_path, worktree, proxy, state, labels):
    seed_foreign(lane_env, 1, state=state, labels=labels)
    snapshot = dict(container(lane_env, NAME))
    run = _go(tmp_path, make_lane_settings(), worktree)
    assert run.state == FAILED, (run.state, run.error)
    assert "holder_conflict" in (run.error or ""), run.error
    assert proxy["built"] == [] and proxy["start_calls"] == 0
    assert lane_env.worker_runs() == []
    assert other_calls_for(lane_env, NAME) == [], "the run's cleanup touched the foreign holder"
    assert container(lane_env, NAME) == snapshot
    _slot_cleaned(lane_env)


def test_a_holder_failure_through_runs_still_sweeps_the_slot(
        make_lane_settings, lane_env, tmp_path, worktree, proxy, monkeypatch):
    """Guard and item 3 through runs.py: `run -d` made our labelled holder, it is not running,
    and the CLI exits non-zero. That is holder_failed, not a conflict, and nothing is left."""
    from subagent.vm import AppleContainerBackend

    original = AppleContainerBackend._run_cli

    def run_cli(self, argv, **kw):
        argv = list(argv)
        if argv[:1] == ["run"] and NAME in argv:
            original(self, argv, **kw)
            data = lane_env.state_json()
            data["containers"][NAME]["state"] = "stopped"
            lane_env.save_state(data)
            return 1, b"", b"simulated: created, failed to start"
        return original(self, argv, **kw)

    monkeypatch.setattr(AppleContainerBackend, "_run_cli", run_cli)
    run = _go(tmp_path, make_lane_settings(), worktree)
    assert run.state == FAILED
    assert "holder_failed" in (run.error or ""), run.error
    assert lane_env.resources() == EMPTY


# --- through session() -------------------------------------------------------------------------


@pytest.mark.parametrize(("state", "labels"), FOREIGN)
def test_session_exit_leaves_the_foreign_holder_and_keeps_the_conflict_error(
        backend, fake, worktree, state, labels):
    seed_foreign(fake, 1, state=state, labels=labels)
    snapshot = dict(container(fake, NAME))
    with pytest.raises(IsolationError) as err, backend.session(1, worktree, slot_token=TOKEN) as vm:
        backend.ensure_gateway(vm)
    assert err.value.reason == "holder_conflict", "destroy must not mask the conflict"
    assert other_calls_for(fake, NAME) == []
    assert container(fake, NAME) == snapshot
    _slot_cleaned(fake)


# --- destroy() directly -------------------------------------------------------------------------


def test_destroy_after_a_conflict_reports_the_holder_neither_removed_nor_failed(
        backend, fake, worktree):
    seed_foreign(fake, 1)
    vm = new_slot(backend, worktree)
    with pytest.raises(IsolationError):
        backend.ensure_gateway(vm)
    report = backend.destroy(vm)  # must not raise DestroyFailed for the holder it left
    assert NAME not in report.removed
    assert NAME not in report.failed
    assert other_calls_for(fake, NAME) == []
    assert container(fake, NAME)["image"] == FOREIGN_IMAGE
    _slot_cleaned(fake)


def test_a_fresh_backend_object_in_the_same_process_honours_the_conflict(
        backend, fake, worktree):
    seed_foreign(fake, 1)
    vm = new_slot(backend, worktree)
    with pytest.raises(IsolationError):
        backend.ensure_gateway(vm)
    fresh(backend).destroy(vm)
    assert other_calls_for(fake, NAME) == []
    assert container(fake, NAME)["image"] == FOREIGN_IMAGE
    _slot_cleaned(fake)


def test_conflict_record_survives_the_verify_copy_of_the_slot(backend, fake, worktree):
    """runs.py destroys `vm`, but verifies on `dataclasses.replace(vm, image_tag=...)`; the
    record belongs to the slot allocation (slot and token), not to one VmSlot object."""
    import dataclasses

    seed_foreign(fake, 1)
    vm = new_slot(backend, worktree)
    with pytest.raises(IsolationError):
        backend.ensure_gateway(vm)
    backend.destroy(dataclasses.replace(vm))
    assert other_calls_for(fake, NAME) == []
    _slot_cleaned(fake)


def test_after_the_name_is_freed_and_a_retry_succeeds_destroy_removes_our_holder(
        backend, fake, worktree):
    seed_foreign(fake, 1)
    vm = new_slot(backend, worktree)
    with pytest.raises(IsolationError):
        backend.ensure_gateway(vm)
    data = fake.state_json()
    data["containers"].pop(NAME)
    fake.save_state(data)
    backend.ensure_gateway(vm)
    assert container(fake, NAME)["labels"].get(LABEL_KEY) == "1"
    report = backend.destroy(vm)
    assert NAME in report.removed
    assert fake.resources() == EMPTY


def test_a_conflict_on_one_slot_does_not_spare_another_slots_holder(backend, fake, worktree):
    seed_foreign(fake, 1)
    vm1 = new_slot(backend, worktree, slot=1)
    with pytest.raises(IsolationError):
        backend.ensure_gateway(vm1)
    vm2 = new_slot(backend, worktree, slot=2)
    backend.ensure_gateway(vm2)
    backend.destroy(vm2)
    assert container(fake, HOLDER.format(2)) is None
    backend.destroy(vm1)
    assert container(fake, NAME)["image"] == FOREIGN_IMAGE


def test_a_new_allocation_of_the_slot_is_not_spared_by_an_old_conflict(
        backend, fake, worktree):
    """The record ends with the destroy of the allocation that saw the conflict."""
    seed_foreign(fake, 1)
    vm = new_slot(backend, worktree)
    with pytest.raises(IsolationError):
        backend.ensure_gateway(vm)
    backend.destroy(vm)
    data = fake.state_json()
    data["containers"].pop(NAME, None)
    fake.save_state(data)
    again = new_slot(backend, worktree, token="slot-token-another-allocation-77")
    backend.ensure_gateway(again)
    backend.destroy(again)
    assert fake.resources() == EMPTY


# --- item 4c: an inspect that fails while reconciling ------------------------------------------


@pytest.mark.parametrize("kind", ["timeout", "cli_failed", "garbage", "empty", "bare-object"])
def test_reconcile_inspect_failure_is_a_conflict_and_destroy_leaves_the_container(
        backend, fake, worktree, on_holder_inspect, kind):
    """The pre-check reads the slot as free, another process takes the name, `run -d` fails on
    it, and the reconciling inspect fails. Ownership is unproven: raise holder_conflict, remove
    nothing, and destroy (whose inspect also fails) leaves it."""
    vm = new_slot(backend, worktree)
    err_hook = inspect_error(kind)

    def hook(real, argv, kw, n):
        if n == 1:
            out = real(argv, **kw)
            seed_foreign(fake, 1)  # taken right after the pre-check
            return out
        return err_hook(real, argv, kw)

    on_holder_inspect(backend, 1, hook)
    with pytest.raises(IsolationError) as err:
        backend.ensure_gateway(vm)
    assert err.value.reason == "holder_conflict"
    assert other_calls_for(fake, NAME) == []
    backend.destroy(vm)
    assert other_calls_for(fake, NAME) == []
    assert container(fake, NAME)["image"] == FOREIGN_IMAGE
    _slot_cleaned(fake)


@pytest.mark.parametrize("kind", ["timeout", "garbage"])
def test_reconcile_inspect_failure_with_our_holder_raises_and_destroy_removes_it_by_label(
        backend, fake, worktree, on_holder_run, on_holder_inspect, kind):
    """`run -d` made and started our labelled holder, then raised; the reconciling inspect
    fails once. The call raises without removing anything; destroy, whose own inspect proves
    our label, removes it."""
    vm = new_slot(backend, worktree)
    on_holder_run(backend, 1, raising("timeout", create=True))
    err_hook = inspect_error(kind)

    def hook(real, argv, kw, n):
        return err_hook(real, argv, kw) if n == 2 else real(argv, **kw)

    on_holder_inspect(backend, 1, hook)
    with pytest.raises(IsolationError) as err:
        backend.ensure_gateway(vm)
    assert err.value.reason == "holder_conflict"
    assert other_calls_for(fake, NAME) == []
    assert container(fake, NAME)["state"] == "running"
    assert len(holder_run_calls(fake, 1)) == 1
    report = backend.destroy(vm)
    assert NAME in report.removed
    assert fake.resources() == EMPTY
