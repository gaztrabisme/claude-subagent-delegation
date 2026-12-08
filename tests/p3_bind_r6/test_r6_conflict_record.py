"""P3-BIND r6: the conflict record is set before the spawn gates, never left stale by a plain
holder failure, and survives a failed destroy. See SPEC.md.

Every test uses its own slot token: the conflict record is process-wide and keyed by
(slot, slot_token), so a shared token could carry a record from one test into another.
"""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
import uuid
from pathlib import Path

import pytest

from subagent.vm import DestroyFailed, IsolationError

from .conftest import (
    FOREIGN_IMAGE,
    HOLDER,
    LABEL_KEY,
    TAG,
    container,
    fresh,
    inspect_error,
    new_slot,
    other_calls_for,
    seed,
    seed_foreign,
)

NAME = HOLDER.format(1)
OTHER = "sha256:" + "b" * 64
REPO = Path(__file__).resolve().parents[2]


@pytest.fixture
def tok() -> str:
    return f"slot-token-{uuid.uuid4().hex}"


def _slot_cleaned(fake):
    res = fake.resources()
    assert res["networks"] == [] and res["volumes"] == [], res
    assert res["containers"] == [NAME], res


def _foreign_kept(fake):
    held = container(fake, NAME)
    assert held is not None, "the foreign holder was removed"
    assert held["image"] == FOREIGN_IMAGE
    assert other_calls_for(fake, NAME) == [], "kill/stop/rm/delete named the foreign holder"


# --- finding 1: record the conflict before the gates -------------------------------------------


def _unlock(fake, vm, lock_file, backend):
    lock_file.write_text(json.dumps({"other/image:v1": "sha256:" + "a" * 64}))


def _digest(fake, vm, lock_file, backend):
    fake.add_image(TAG, OTHER)


def _nat(fake, vm, lock_file, backend):
    fake.edit_network(vm.network, mode="nat")


GATES = [
    pytest.param(_unlock, "image_unlocked", id="image_unlocked"),
    pytest.param(_digest, "image_digest_mismatch", id="image_digest_mismatch"),
    pytest.param(_nat, "network_not_internal", id="network_not_internal"),
]

SEEN = [
    pytest.param("running", None, False, id="foreign-running"),
    pytest.param("stopped", None, False, id="foreign-stopped"),
    pytest.param("running", {LABEL_KEY: "2"}, False, id="foreign-other-slot"),
    pytest.param("running", None, True, id="unreadable-first-inspect"),
]


def _garble_first_inspect(backend, on_holder_inspect):
    bad = inspect_error("garbage")

    def hook(real, argv, kw, n):
        return bad(real, argv, kw) if n == 1 else real(argv, **kw)

    on_holder_inspect(backend, 1, hook)


@pytest.mark.parametrize(("breakit", "reason"), GATES)
@pytest.mark.parametrize(("state", "labels", "unreadable"), SEEN)
def test_gate_refusal_after_seeing_a_foreign_holder_spares_it_in_destroy(
        backend, fake, worktree, lock_file, on_holder_inspect, tok,
        breakit, reason, state, labels, unreadable):
    seed_foreign(fake, 1, state=state, labels=labels)
    vm = new_slot(backend, worktree, token=tok)
    breakit(fake, vm, lock_file, backend)
    if unreadable:
        _garble_first_inspect(backend, on_holder_inspect)
    with pytest.raises(IsolationError) as err:
        backend.ensure_gateway(vm)
    assert err.value.reason == reason
    backend.destroy(vm)
    _foreign_kept(fake)
    _slot_cleaned(fake)


@pytest.mark.parametrize(("state", "labels", "unreadable"), SEEN)
def test_cancel_after_seeing_a_foreign_holder_spares_it_in_destroy(
        backend, fake, worktree, on_holder_inspect, tok, state, labels, unreadable):
    """cancel() lands right after the first holder inspect, so the post-gate cancel check
    raises. The foreign holder seen by that inspect must survive destroy."""
    seed_foreign(fake, 1, state=state, labels=labels)
    vm = new_slot(backend, worktree, token=tok)
    bad = inspect_error("garbage")

    def hook(real, argv, kw, n):
        out = bad(real, argv, kw) if (unreadable and n == 1) else real(argv, **kw)
        if n == 1:
            backend.cancel()
        return out

    on_holder_inspect(backend, 1, hook)
    with pytest.raises(IsolationError) as err:
        backend.ensure_gateway(vm)
    assert err.value.reason == "cancelled"
    fresh(backend).destroy(vm)  # cleanup from another backend object in this process
    _foreign_kept(fake)
    _slot_cleaned(fake)


def test_gate_refusal_after_a_foreign_holder_through_session_spares_it(
        backend, fake, worktree, tok):
    seed_foreign(fake, 1)
    fake.add_image(TAG, OTHER)
    with pytest.raises(IsolationError) as err, backend.session(1, worktree, slot_token=tok) as vm:
        backend.ensure_gateway(vm)
    assert err.value.reason == "image_digest_mismatch"
    _foreign_kept(fake)
    _slot_cleaned(fake)


def test_gate_refusal_on_an_empty_slot_records_nothing(backend, fake, worktree, tok):
    """Guard: with no holder seen, a gate refusal records no conflict; a holder that is ours
    and appears later is swept by destroy as before."""
    vm = new_slot(backend, worktree, token=tok)
    fake.add_image(TAG, OTHER)
    with pytest.raises(IsolationError):
        backend.ensure_gateway(vm)
    fake.add_image(TAG, "sha256:" + "a" * 64)
    backend.ensure_gateway(vm)
    report = backend.destroy(vm)
    assert NAME in report.removed
    assert fake.resources() == {"networks": [], "volumes": [], "containers": []}


# --- finding 2 (coordinator item 2): no stale record after a plain holder failure -------------


def _destroy_with_unreadable_holder_inspect(backend, on_holder_inspect):
    """destroy() whose first holder inspect from now on prints garbage; a recorded conflict
    then leaves the holder, an unrecorded slot sweeps it by name."""
    bad = inspect_error("garbage")
    seen = [0]

    def hook(real, argv, kw, n):
        seen[0] += 1
        return bad(real, argv, kw) if seen[0] == 1 else real(argv, **kw)

    on_holder_inspect(backend, 1, hook)
    return backend.destroy


def test_holder_failed_after_an_earlier_conflict_leaves_no_stale_record(
        backend, fake, worktree, on_holder_inspect, tok):
    """Conflict, the name is freed, the retry finds no holder and `run -d` fails
    (holder_failed). The old record must be gone: our own labelled holder that later stands
    on the name is removed by destroy even when destroy cannot read it first."""
    seed_foreign(fake, 1)
    vm = new_slot(backend, worktree, token=tok)
    with pytest.raises(IsolationError) as err:
        backend.ensure_gateway(vm)
    assert err.value.reason == "holder_conflict"
    data = fake.state_json()
    data["containers"].pop(NAME)
    fake.save_state(data)
    fake.scenario(run_error_before_start=True)
    with pytest.raises(IsolationError) as err:
        backend.ensure_gateway(vm)
    assert err.value.reason == "holder_failed"
    fake.clear_scenario("run_error_before_start")
    seed(fake, 1, state="running", labels={LABEL_KEY: "1"}, image=vm.image_tag,
         network="default")
    destroy = _destroy_with_unreadable_holder_inspect(backend, on_holder_inspect)
    report = destroy(vm)
    assert NAME in report.removed
    assert fake.resources() == {"networks": [], "volumes": [], "containers": []}


def test_holder_failed_when_the_seen_foreign_holder_vanished_leaves_no_record(
        backend, fake, worktree, on_holder_inspect, on_holder_run, tok):
    """The first inspect sees a foreign holder (recorded under item 1); it vanishes before
    `run -d`, which then fails with nothing there (holder_failed). That record must be cleared:
    destroy then sweeps the name as for any unrecorded slot."""
    seed_foreign(fake, 1)
    vm = new_slot(backend, worktree, token=tok)

    def vanish_then_fail(real, argv, kw):
        data = fake.state_json()
        data["containers"].pop(NAME, None)
        fake.save_state(data)
        return 1, b"", b"simulated start failure"

    on_holder_run(backend, 1, vanish_then_fail)
    with pytest.raises(IsolationError) as err:
        backend.ensure_gateway(vm)
    assert err.value.reason == "holder_failed"
    seed(fake, 1, state="running", labels={LABEL_KEY: "1"}, image=vm.image_tag,
         network="default")
    destroy = _destroy_with_unreadable_holder_inspect(backend, on_holder_inspect)
    report = destroy(vm)
    assert NAME in report.removed
    assert fake.resources() == {"networks": [], "volumes": [], "containers": []}


# --- finding 2 (review): a failed destroy keeps the record -------------------------------------


def _leftover_run_container(fake):
    data = fake.state_json()
    data["containers"]["subagent-run-1"] = {
        "image": TAG, "network": "subagent-net-1", "volumes": [], "rm": False,
        "state": "stopped", "env": [], "user": None, "labels": {},
    }
    fake.save_state(data)


def _fail_container(fake):
    _leftover_run_container(fake)
    fake.scenario(fail_container_rm=True)
    return ("fail_container_rm",)


def _fail_volume(fake):
    fake.scenario(fail_volume_delete=True)
    return ("fail_volume_delete",)


def _fail_network(fake):
    fake.scenario(fail_network_delete=True)
    return ("fail_network_delete",)


STEPS = [
    pytest.param(_fail_container, id="container-step"),
    pytest.param(_fail_volume, id="volume-step"),
    pytest.param(_fail_network, id="network-step"),
]


@pytest.mark.parametrize("breakit", STEPS)
@pytest.mark.parametrize("retry_on_fresh", [False, True], ids=["same-object", "fresh-object"])
def test_a_failed_destroy_keeps_the_record_and_the_retry_spares_the_foreign_holder(
        backend, fake, worktree, tok, breakit, retry_on_fresh):
    seed_foreign(fake, 1)
    vm = new_slot(backend, worktree, token=tok)
    with pytest.raises(IsolationError) as err:
        backend.ensure_gateway(vm)
    assert err.value.reason == "holder_conflict"
    knobs = breakit(fake)
    with pytest.raises(DestroyFailed):
        backend.destroy(vm)
    _foreign_kept(fake)
    fake.clear_scenario(*knobs)
    again = fresh(backend) if retry_on_fresh else backend
    again.destroy(vm)
    _foreign_kept(fake)
    _slot_cleaned(fake)


@pytest.mark.parametrize("breakit", STEPS)
def test_two_failed_destroys_then_success_spare_the_foreign_holder(
        backend, fake, worktree, tok, breakit):
    seed_foreign(fake, 1, state="stopped")
    vm = new_slot(backend, worktree, token=tok)
    with pytest.raises(IsolationError):
        backend.ensure_gateway(vm)
    knobs = breakit(fake)
    for _ in range(2):
        with pytest.raises(DestroyFailed):
            backend.destroy(vm)
    fake.clear_scenario(*knobs)
    backend.destroy(vm)
    _foreign_kept(fake)
    _slot_cleaned(fake)


# --- review finding 3: ruff on vm.py ------------------------------------------------------------


def _ruff() -> list[str] | None:
    exe = Path(sys.executable).with_name("ruff")
    if exe.exists():
        return [str(exe)]
    found = shutil.which("ruff")
    return [found] if found else None


def test_ruff_is_clean_on_vm_py():
    cmd = _ruff()
    if cmd is None:
        pytest.skip("ruff is not installed in this environment")
    proc = subprocess.run([*cmd, "check", "src/subagent/vm.py"], cwd=REPO,
                          capture_output=True, text=True, timeout=120)
    assert proc.returncode == 0, proc.stdout + proc.stderr
