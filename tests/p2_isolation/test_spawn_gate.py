"""The unprivileged spawn gate: every failure refuses the spawn, fail-closed, with a name."""

from __future__ import annotations

import json

import pytest

from subagent.vm import REFUSAL_REASONS, SpawnRefused

from .conftest import GOOD, OTHER, TAG, new_slot


@pytest.fixture
def vm(backend, worktree):
    return new_slot(backend, worktree)


def refused(backend, vm, reason, fake):
    with pytest.raises(SpawnRefused) as err:
        backend.run(vm, ["true"])
    assert err.value.reason == reason
    assert reason in REFUSAL_REASONS
    assert err.value.detail
    assert fake.worker_runs() == [], "a refused spawn must not start the worker container"


def test_gate_passes_for_a_healthy_slot(backend, vm):
    gate = backend.check_spawn(vm)
    assert gate.image_digest == GOOD
    assert (gate.subnet, gate.gateway) == ("10.77.1.0/29", "10.77.1.1")


def test_run_checks_the_gate_before_starting_the_worker(backend, vm, fake):
    backend.run(vm, ["true"])
    order = [c["sub"] for c in fake.calls()]
    after_create = order[order.index("volume create") + 1:]
    run_at = after_create.index("run")
    for needed in ("network inspect", "image inspect", "volume inspect"):
        assert needed in after_create[:run_at], needed


def test_missing_network_refuses(backend, vm, fake):
    fake.drop_network(vm.network)
    refused(backend, vm, "network_missing", fake)


def test_network_that_is_not_internal_refuses(backend, vm, fake):
    fake.edit_network(vm.network, mode="nat")
    refused(backend, vm, "network_not_internal", fake)


def test_wrong_subnet_refuses(backend, vm, fake):
    fake.edit_network(vm.network, subnet="10.77.2.0/29")
    refused(backend, vm, "subnet_mismatch", fake)


def test_wrong_gateway_refuses(backend, vm, fake):
    fake.edit_network(vm.network, gateway="10.77.1.6")
    refused(backend, vm, "gateway_mismatch", fake)


def test_unreadable_network_inspect_refuses(backend, vm, fake):
    fake.scenario(network_inspect_raw="this is not json")
    refused(backend, vm, "inspect_unreadable", fake)


def test_empty_network_inspect_refuses(backend, vm, fake):
    fake.scenario(network_inspect_raw="[]")
    refused(backend, vm, "network_missing", fake)


def test_image_digest_mismatch_refuses(backend, vm, fake):
    fake.scenario(image_digest={TAG: OTHER})
    refused(backend, vm, "image_digest_mismatch", fake)


def test_image_missing_from_the_local_store_refuses(backend, vm, fake):
    fake.remove_image(TAG)
    refused(backend, vm, "image_missing", fake)


def test_tag_absent_from_the_lock_refuses(backend, vm, fake, lock_file):
    lock_file.write_text(json.dumps({"some-other:v9": GOOD}))
    refused(backend, vm, "image_unlocked", fake)


@pytest.mark.parametrize("content", [
    None, "", "not json", "[]", json.dumps({TAG: "latest"}), json.dumps({TAG: "sha256:abc"}),
    json.dumps({TAG: 5}), json.dumps({TAG: "sha256:" + "G" * 64}),
])
def test_missing_or_malformed_lock_refuses(backend, vm, fake, lock_file, content):
    if content is None:
        lock_file.unlink()
    else:
        lock_file.write_text(content)
    with pytest.raises(SpawnRefused) as err:
        backend.run(vm, ["true"])
    assert err.value.reason in {"lock_invalid", "image_unlocked"}
    assert fake.worker_runs() == []


def test_volume_missing_refuses(backend, vm, fake):
    data = fake.state_json()
    data["volumes"].pop(vm.volume)
    fake.save_state(data)
    refused(backend, vm, "volume_missing", fake)


def test_volume_with_the_wrong_size_refuses(backend, vm, fake):
    fake.edit_volume(vm.volume, size=512 * 1024**3)
    refused(backend, vm, "volume_size_mismatch", fake)


def test_container_cli_missing_refuses(backend, vm, fake, monkeypatch, tmp_path):
    empty = tmp_path / "empty-bin"
    empty.mkdir()
    monkeypatch.setenv("PATH", str(empty))
    with pytest.raises(SpawnRefused) as err:
        backend.run(vm, ["true"])
    assert err.value.reason == "cli_unavailable"


def test_a_gate_failure_is_never_retried_around_by_run_next_time(backend, vm, fake):
    fake.drop_network(vm.network)
    for _ in range(2):
        with pytest.raises(SpawnRefused):
            backend.run(vm, ["true"])
    assert fake.worker_runs() == []


@pytest.mark.parametrize("ref", [
    "img@sha256:" + "a" * 64, "docker.io/library/img@sha256:" + "a" * 64, "a" * 64,
    "sha256:" + "a" * 64, "", "no-tag",
])
def test_unsafe_image_refs_are_refused_before_anything_is_created(backend, fake, worktree, ref):
    from .conftest import TOKEN

    with pytest.raises(SpawnRefused) as err:
        backend.create(1, worktree, slot_token=TOKEN, image_tag=ref)
    assert err.value.reason == "image_ref_unsafe"
    assert fake.subs("network create", "volume create") == []


def test_verify_is_gated_on_the_image_too(backend, vm, fake):
    fake.scenario(image_digest={TAG: OTHER})
    with pytest.raises(SpawnRefused) as err:
        backend.verify(vm, ["true"])
    assert err.value.reason == "image_digest_mismatch"
    assert fake.named_runs("subagent-verify-") == []


def test_verify_does_not_need_the_slot_network(backend, vm, fake):
    fake.drop_network(vm.network)
    result = backend.verify(vm, ["true"])
    assert result.exit_code == 0


def test_live_canary_runs_before_each_worker_run_and_passes(make_backend, fake, worktree):
    b = make_backend(canary="live")
    vm = new_slot(b, worktree)
    b.run(vm, ["true"])
    b.run(vm, ["true"])
    canaries = fake.named_runs("subagent-canary-")
    assert len(canaries) == 2
    parsed = canaries[0]["parsed"]
    assert parsed["other"]["network"] == vm.network
    assert "--rm" in parsed["bools"] and "--read-only" in parsed["bools"]
    assert all(not v.startswith(("/", ".", "~")) for v in parsed["volumes"])
    assert len(fake.worker_runs()) == 2


def test_failed_canary_refuses_the_spawn(make_backend, fake, worktree):
    b = make_backend(canary="live")
    vm = new_slot(b, worktree)
    fake.scenario(canary="fail")
    with pytest.raises(SpawnRefused) as err:
        b.run(vm, ["true"])
    assert err.value.reason == "canary_failed"
    assert fake.worker_runs() == []
    assert fake.state_json()["containers"] == {}
