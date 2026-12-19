"""Bounded CLI calls, stricter env names, a safe lock location, a clean volume, cleanup quirks."""

from __future__ import annotations

import plistlib
import time

import pytest

from subagent.vm import DestroyFailed, IsolationError, SpawnRefused, render_launchd_plist

from .conftest import new_slot


@pytest.fixture
def quick(make_backend):
    # 3 s, not 0.5: the fake CLI is a Python script and its setup calls ran past 0.5 s under full-suite load.
    return make_backend(cli_timeout=3.0)


def test_a_hung_gate_call_times_out_and_the_worker_never_starts(quick, fake, worktree):
    vm = new_slot(quick, worktree)
    fake.scenario(hang_on=["image inspect"])
    start = time.monotonic()
    with pytest.raises(IsolationError) as err:
        quick.run(vm, ["true"])
    assert err.value.reason == "timeout"
    assert time.monotonic() - start < 30
    assert fake.worker_runs() == []


def test_a_hung_transfer_times_out_and_removes_the_helper(quick, fake, worktree, tmp_path):
    vm = new_slot(quick, worktree)
    fake.scenario(hang_on=["exec"])
    start = time.monotonic()
    with pytest.raises(IsolationError) as err:
        quick.copy_in(vm)
    assert err.value.reason == "timeout"
    assert time.monotonic() - start < 60
    assert fake.state_json()["containers"] == {}
    state = tmp_path / "vmstate"
    assert not state.exists() or list(state.rglob("*")) == []


def test_destroy_does_not_hang_and_does_not_claim_success_when_existence_is_unknown(
        quick, fake, worktree):
    vm = new_slot(quick, worktree)
    fake.scenario(hang_on=["inspect"])
    start = time.monotonic()
    with pytest.raises(DestroyFailed):
        quick.destroy(vm)
    assert time.monotonic() - start < 90
    assert fake.resources()["networks"] == [] and fake.resources()["volumes"] == []


def test_launchd_job_logs_its_errors():
    data = plistlib.loads(render_launchd_plist())
    path = data["StandardErrorPath"]
    assert path.startswith("/var/log/") and path.endswith(".log")


@pytest.mark.parametrize("name", [
    "DB_CREDENTIALS", "AWS_CREDENTIAL_FILE", "MYSQL_PASSWD", "BASIC_AUTH", "AUTH", "SESSION_COOKIE",
    "COOKIE", "GH_PAT", "PAT", "AUTHORIZATION", "PRIVATE_KEY", "auth_header",
])
def test_more_credential_shaped_env_names_are_refused(backend, worktree, fake, name):
    vm = new_slot(backend, worktree)
    with pytest.raises(SpawnRefused) as err:
        backend.run(vm, ["true"], env={name: "x"})
    assert err.value.reason == "env_refused"
    assert fake.worker_runs() == []


@pytest.mark.parametrize("name", ["GIT_AUTHOR_NAME", "PATH_EXTRA", "PLAIN", "PATTERN", "TZ"])
def test_ordinary_names_that_merely_contain_those_letters_still_pass(backend, worktree, fake, name):
    vm = new_slot(backend, worktree)
    backend.run(vm, ["true"], env={name: "x"})
    assert len(fake.worker_runs()) == 1


def test_a_lock_file_inside_the_worktree_is_not_a_trust_anchor(make_backend, fake, worktree):
    import json

    from .conftest import GOOD, TAG

    lock = worktree / "vm_images.lock"
    lock.write_text(json.dumps({TAG: GOOD}))
    b = make_backend(lock_path=lock)
    vm = new_slot(b, worktree)
    with pytest.raises(SpawnRefused) as err:
        b.run(vm, ["true"])
    assert err.value.reason == "lock_invalid"
    assert fake.worker_runs() == []


def test_a_relative_lock_path_resolving_into_the_worktree_is_refused(
        make_backend, fake, worktree, monkeypatch):
    import json
    from pathlib import Path

    from .conftest import GOOD, TAG

    (worktree / "vm_images.lock").write_text(json.dumps({TAG: GOOD}))
    b = make_backend(lock_path=Path("vm_images.lock"))
    vm = new_slot(b, worktree)
    monkeypatch.chdir(worktree)
    with pytest.raises(SpawnRefused) as err:
        b.run(vm, ["true"])
    assert err.value.reason == "lock_invalid"


def test_copy_in_empties_the_volume_first(backend, fake, worktree):
    vm = new_slot(backend, worktree)
    backend.copy_in(vm)
    vol = fake.volume_dir(vm.volume)
    (vol / "leftover.txt").write_text("from a previous run\n")
    (vol / "src" / "junk.py").write_text("junk\n")
    before = len(fake.subs("exec"))
    backend.copy_in(vm)
    assert not (vol / "leftover.txt").exists() and not (vol / "src" / "junk.py").exists()
    assert (vol / "src" / "a.py").read_text() == "print('a')\n"
    new = [c["command"] for c in fake.subs("exec")[before:]]
    clear = ["find", "/workspace", "-mindepth", "1", "-delete"]
    assert clear in new
    assert new.index(clear) < next(i for i, c in enumerate(new) if c[0] == "tar")


def test_the_transfer_helper_has_resource_limits_and_a_read_only_root(backend, fake, worktree):
    vm = new_slot(backend, worktree)
    backend.copy_in(vm)
    parsed = fake.named_runs("subagent-xfer-")[0]["parsed"]
    assert parsed["other"].get("cpus") and parsed["other"].get("memory")
    assert "--read-only" in parsed["bools"]


def test_a_network_create_that_errors_after_creating_leaves_nothing_behind(
        backend, fake, worktree):
    fake.scenario(network_create_fails_after_creating=True)
    with pytest.raises(IsolationError):
        new_slot(backend, worktree)
    assert fake.resources() == {"networks": [], "volumes": [], "containers": []}
