"""vm_images.lock and the by-digest check of a locally tagged image (S230)."""

from __future__ import annotations

import json

import pytest

from subagent.vm import ImageLockError, load_image_lock

from .conftest import GOOD, TAG, new_slot


def test_lock_is_a_json_map_of_tag_to_digest(tmp_path):
    path = tmp_path / "vm_images.lock"
    path.write_text(json.dumps({TAG: GOOD, "subagent-verify:v1": "sha256:" + "c" * 64}))
    assert load_image_lock(path) == {TAG: GOOD, "subagent-verify:v1": "sha256:" + "c" * 64}


@pytest.mark.parametrize("content", [
    "", "nope", "[]", "null", json.dumps({"": GOOD}), json.dumps({TAG: "latest"}),
    json.dumps({TAG: "sha256:" + "a" * 63}), json.dumps({TAG: 7}),
    json.dumps({"img@sha256:" + "a" * 64: GOOD}), json.dumps({"a" * 64: GOOD}),
])
def test_malformed_lock_raises(tmp_path, content):
    path = tmp_path / "vm_images.lock"
    path.write_text(content)
    with pytest.raises(ImageLockError):
        load_image_lock(path)


def test_missing_lock_raises(tmp_path):
    with pytest.raises(ImageLockError):
        load_image_lock(tmp_path / "absent.lock")


def test_spawn_inspects_the_tag_and_compares_the_digest_before_run(backend, fake, worktree):
    vm = new_slot(backend, worktree)
    backend.run(vm, ["true"])
    inspects = fake.subs("image inspect")
    assert inspects and inspects[0]["argv"][-1] == TAG
    order = [c["sub"] for c in fake.calls()]
    assert order.index("image inspect") < len(order) - 1 - order[::-1].index("run")


def test_image_is_inspected_again_on_every_spawn(backend, fake, worktree):
    vm = new_slot(backend, worktree)
    backend.run(vm, ["true"])
    backend.run(vm, ["true"])
    backend.verify(vm, ["true"])
    assert len(fake.subs("image inspect")) >= 3


def test_a_retag_between_two_spawns_is_caught_on_the_second(backend, fake, worktree):
    from subagent.vm import SpawnRefused

    vm = new_slot(backend, worktree)
    backend.run(vm, ["true"])
    fake.scenario(image_digest={TAG: "sha256:" + "d" * 64})
    with pytest.raises(SpawnRefused):
        backend.run(vm, ["true"])
    assert len(fake.worker_runs()) == 1


def test_runtime_never_pulls_builds_or_changes_images(backend, fake, worktree):
    vm = new_slot(backend, worktree)
    backend.copy_in(vm)
    backend.run(vm, ["true"])
    backend.verify(vm, ["true"])
    backend.destroy(vm)
    for call in fake.calls():
        assert call["sub"] in {
            "version", "network create", "network inspect", "network delete", "network rm",
            "volume create", "volume inspect", "volume delete", "volume rm", "image inspect",
            "run", "exec", "kill", "stop", "rm", "delete", "inspect", "list", "ls", "start",
            "network list", "network ls", "volume list", "volume ls", "system", "image list",
            "image ls",
        }, call["argv"]
        assert not any("@sha256" in a for a in call["argv"])


def test_a_run_by_digest_would_fail_offline_so_it_is_never_attempted(backend, fake, worktree):
    # The fake, like the real CLI, errors on `image@sha256:` and on bare ids (registry 401).
    vm = new_slot(backend, worktree)
    result = backend.run(vm, ["true"])
    assert result.exit_code == 0
