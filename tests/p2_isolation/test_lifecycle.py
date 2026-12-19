"""create and destroy: per-slot network and volume, no root, cleanup that always completes."""

from __future__ import annotations

import inspect

import pytest

from subagent.vm import (
    AppleContainerBackend,
    IsolationBackend,
    IsolationError,
    SpawnRefused,
)

from .conftest import TAG, TOKEN, flag, new_slot


def test_apple_backend_implements_the_four_call_protocol(backend):
    assert isinstance(backend, IsolationBackend)
    for name in ("create", "run", "verify", "destroy"):
        assert callable(getattr(IsolationBackend, name))
    assert list(inspect.signature(AppleContainerBackend.create).parameters)[:3] == [
        "self", "slot", "worktree"]


def test_create_makes_one_internal_network_with_the_fixed_slot_subnet(backend, fake, worktree):
    vm = new_slot(backend, worktree, slot=3)
    (call,) = fake.subs("network create")
    argv = call["argv"]
    assert "--internal" in argv
    assert flag(argv, "--subnet") == ["10.77.3.0/29"]
    assert argv[-1] == vm.network == "subagent-net-3"
    assert (vm.subnet, vm.gateway, vm.guest_ip) == ("10.77.3.0/29", "10.77.3.1", "10.77.3.2")
    assert vm.proxy_port == 8787 and vm.worktree == worktree


def test_create_makes_a_sized_volume_for_the_slot(backend, fake, worktree):
    vm = new_slot(backend, worktree, slot=2)
    (call,) = fake.subs("volume create")
    assert flag(call["argv"], "-s") == ["2G"]
    assert call["argv"][-1] == vm.volume == "subagent-vol-2"
    assert fake.state_json()["volumes"]["subagent-vol-2"]["size"] == 2 * 1024**3


def test_volume_size_comes_from_config(make_backend, fake, worktree):
    b = make_backend(volume_size="1G")
    new_slot(b, worktree)
    assert flag(fake.subs("volume create")[0]["argv"], "-s") == ["1G"]


def test_slot_object_never_shows_the_token(backend, worktree):
    vm = new_slot(backend, worktree)
    assert TOKEN not in repr(vm) and TOKEN not in str(vm)


def test_slots_are_independent(backend, fake, worktree, tmp_path):
    other = tmp_path / "wt2"
    other.mkdir()
    a = new_slot(backend, worktree, slot=1)
    b = backend.create(2, other, slot_token="other-token-000000")
    nets = fake.state_json()["networks"]
    assert nets["subagent-net-1"]["subnet"] == "10.77.1.0/29"
    assert nets["subagent-net-2"]["subnet"] == "10.77.2.0/29"
    backend.destroy(a)
    assert fake.resources()["networks"] == ["subagent-net-2"]
    assert fake.resources()["volumes"] == ["subagent-vol-2"]
    backend.destroy(b)


@pytest.mark.parametrize("slot", [0, -1, 5, 99])
def test_slot_outside_the_configured_range_is_refused_before_anything_is_created(
        backend, fake, worktree, slot):
    with pytest.raises(SpawnRefused) as err:
        backend.create(slot, worktree, slot_token=TOKEN)
    assert err.value.reason == "slot_out_of_range"
    assert fake.subs("network create", "volume create") == []


def test_existing_slot_network_is_refused_and_left_alone(backend, fake, worktree):
    new_slot(backend, worktree, slot=1)
    with pytest.raises(SpawnRefused) as err:
        new_slot(backend, worktree, slot=1)
    assert err.value.reason == "slot_in_use"
    assert "subagent-net-1" in fake.resources()["networks"]


def test_missing_worktree_is_refused_before_anything_is_created(backend, fake, tmp_path):
    with pytest.raises(SpawnRefused) as err:
        backend.create(1, tmp_path / "nope", slot_token=TOKEN)
    assert err.value.reason == "worktree_missing"
    assert fake.subs("network create", "volume create") == []


def test_a_main_checkout_is_not_a_dedicated_worktree(backend, fake, worktree):
    (worktree / ".git").unlink()
    (worktree / ".git").mkdir()
    with pytest.raises(SpawnRefused) as err:
        new_slot(backend, worktree)
    assert err.value.reason == "worktree_is_main_checkout"
    assert fake.resources() == {"networks": [], "volumes": [], "containers": []}


def test_network_that_comes_back_with_the_wrong_subnet_is_refused_and_removed(
        backend, fake, worktree):
    fake.scenario(network_create_subnet_override="10.88.1.0/29")
    with pytest.raises(SpawnRefused) as err:
        new_slot(backend, worktree)
    assert err.value.reason == "subnet_mismatch"
    assert fake.resources() == {"networks": [], "volumes": [], "containers": []}


def test_failed_volume_create_removes_the_network_it_made(backend, fake, worktree):
    fake.scenario(fail_volume_create=True)
    with pytest.raises(IsolationError):
        new_slot(backend, worktree)
    assert fake.resources() == {"networks": [], "volumes": [], "containers": []}


def test_failed_network_create_leaves_nothing_behind(backend, fake, worktree):
    fake.scenario(fail_network_create=True)
    with pytest.raises(IsolationError):
        new_slot(backend, worktree)
    assert fake.resources() == {"networks": [], "volumes": [], "containers": []}


def test_destroy_removes_container_volume_and_network(backend, fake, worktree):
    vm = new_slot(backend, worktree)
    backend.run(vm, ["true"])
    report = backend.destroy(vm)
    assert fake.resources() == {"networks": [], "volumes": [], "containers": []}
    assert not report.failed


def test_destroy_is_idempotent_even_though_the_cli_errors_on_absent_things(
        backend, fake, worktree):
    vm = new_slot(backend, worktree)
    backend.destroy(vm)
    second = backend.destroy(vm)
    assert second.failed == {}
    assert tuple(second.removed) == ()


def test_destroy_cleans_up_after_a_failed_run(backend, fake, worktree):
    fake.scenario(run_exit=7, run_leave_container=True)
    vm = new_slot(backend, worktree)
    result = backend.run(vm, ["false"])
    assert result.exit_code == 7
    assert fake.resources()["containers"] == ["subagent-run-1"]
    backend.destroy(vm)
    assert fake.resources() == {"networks": [], "volumes": [], "containers": []}


def test_destroy_stops_a_hung_container_before_removing_it(backend, fake, worktree):
    fake.scenario(run_hang=True)
    vm = new_slot(backend, worktree)
    result = backend.run(vm, ["sleep", "1000"], timeout=0.5)
    assert result.timed_out is True
    backend.destroy(vm)
    assert fake.resources() == {"networks": [], "volumes": [], "containers": []}


def test_destroy_keeps_going_when_one_removal_fails_then_reports_it(backend, fake, worktree):
    from subagent.vm import DestroyFailed

    vm = new_slot(backend, worktree)
    fake.scenario(fail_volume_delete=True)
    with pytest.raises(DestroyFailed) as err:
        backend.destroy(vm)
    assert fake.resources()["networks"] == []
    assert fake.resources()["volumes"] == ["subagent-vol-1"]
    assert "subagent-vol-1" in err.value.report.failed
    fake.clear_scenario("fail_volume_delete")
    again = backend.destroy(vm)
    assert again.failed == {} and fake.resources()["volumes"] == []


def test_session_context_destroys_even_when_the_body_raises(backend, fake, worktree):
    with pytest.raises(RuntimeError), backend.session(1, worktree, slot_token=TOKEN) as vm:
        assert vm.network in fake.resources()["networks"]
        raise RuntimeError("worker blew up")
    assert fake.resources() == {"networks": [], "volumes": [], "containers": []}


def test_session_context_destroys_on_normal_exit(backend, fake, worktree):
    with backend.session(2, worktree, slot_token=TOKEN):
        pass
    assert fake.resources() == {"networks": [], "volumes": [], "containers": []}


def test_only_the_container_cli_is_ever_started_and_never_root_tools(
        backend, fake, worktree, spawned):
    vm = new_slot(backend, worktree)
    backend.copy_in(vm)
    backend.run(vm, ["true"])
    backend.verify(vm, ["true"])
    backend.destroy(vm)
    # v2: tracked-only copy-in asks host git (fsmonitor and hooks off) for the
    # tracked paths; still no root tool.
    assert spawned and set(spawned) == {"container", "git"}
    assert fake.forbidden_calls() == []


def test_no_call_ever_uses_all_prune_or_a_state_changing_image_command(
        backend, fake, worktree):
    vm = new_slot(backend, worktree)
    backend.copy_in(vm)
    backend.run(vm, ["true"])
    backend.destroy(vm)
    for call in fake.calls():
        argv = call["argv"]
        assert "--all" not in argv and "prune" not in argv
        if call["sub"] in ("kill", "stop", "rm", "delete"):
            assert "-a" not in argv
        assert call["sub"] not in ("image pull", "image build", "image rm", "image delete",
                                   "image tag", "image load", "image prune")


def test_image_tag_is_part_of_the_slot(backend, worktree):
    vm = new_slot(backend, worktree)
    assert vm.image_tag == TAG
