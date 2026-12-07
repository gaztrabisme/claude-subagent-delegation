"""P3-BIND r5 items 2, 3, 4a and 4b: the holder passes the spawn gates; a non-zero run that
leaves our stopped holder is holder_failed; inspect must be a list; cancel after the lock."""

from __future__ import annotations

import dataclasses
import json
import threading

import pytest

from subagent.vm import IsolationError

from .conftest import (
    GOOD,
    HOLDER,
    LABEL_KEY,
    TAG,
    container,
    destructive_calls,
    holder_run_calls,
    new_slot,
    seed,
)

NAME = HOLDER.format(1)
OTHER = "sha256:" + "b" * 64


# --- item 2: the image-lock and network gates ----------------------------------------------


def _set_lock(lock_file, data):
    lock_file.write_text(json.dumps(data))


GATE_CASES = [
    pytest.param(lambda fake, vm, lock: fake.add_image(TAG, OTHER),
                 "image_digest_mismatch", id="digest-mismatch"),
    pytest.param(lambda fake, vm, lock: fake.remove_image(TAG),
                 "image_missing", id="image-missing"),
    pytest.param(lambda fake, vm, lock: _set_lock(lock, {"other/image:v1": GOOD}),
                 "image_unlocked", id="image-unlocked"),
    pytest.param(lambda fake, vm, lock: lock.write_text("not json"),
                 "lock_invalid", id="lock-unreadable"),
    pytest.param(lambda fake, vm, lock: fake.edit_network(vm.network, mode="nat"),
                 "network_not_internal", id="network-not-internal"),
    pytest.param(lambda fake, vm, lock: fake.edit_network(vm.network, gateway="10.77.1.9"),
                 "gateway_mismatch", id="gateway-mismatch"),
    pytest.param(lambda fake, vm, lock: fake.edit_network(vm.network, subnet="10.77.9.0/29"),
                 "subnet_mismatch", id="subnet-mismatch"),
    pytest.param(lambda fake, vm, lock: fake.drop_network(vm.network),
                 "network_missing", id="network-missing"),
]


@pytest.mark.parametrize(("breakit", "reason"), GATE_CASES)
def test_holder_is_not_run_when_a_gate_refuses(
        backend, fake, worktree, lock_file, breakit, reason):
    vm = new_slot(backend, worktree)
    breakit(fake, vm, lock_file)
    with pytest.raises(IsolationError) as err:
        backend.ensure_gateway(vm)
    assert err.value.reason == reason
    assert holder_run_calls(fake, 1) == [], "the holder was run past a refusing gate"
    assert container(fake, NAME) is None


@pytest.mark.parametrize("image", ["-evil:latest", "evil image:v1",
                                   "img@sha256:" + "a" * 64, "a" * 64])
def test_unsafe_holder_image_ref_is_refused_before_any_run(backend, fake, worktree, image):
    vm = dataclasses.replace(new_slot(backend, worktree), image_tag=image)
    with pytest.raises(IsolationError) as err:
        backend.ensure_gateway(vm)
    assert err.value.reason == "image_ref_unsafe"
    assert holder_run_calls(fake, 1) == []


def test_bridge_proxy_builds_nothing_when_the_holder_gate_refuses(
        backend, fake, worktree, monkeypatch):
    built = []

    class Stub:
        def __init__(self, *a, **k):
            built.append(1)

    monkeypatch.setattr("subagent.vm.BridgeProxy", Stub)
    vm = new_slot(backend, worktree)
    fake.add_image(TAG, OTHER)
    with pytest.raises(IsolationError) as err:
        backend.bridge_proxy(vm, [], max_request_bytes=1000, max_response_bytes=1000,
                             max_requests=5, max_tokens=100)
    assert err.value.reason == "image_digest_mismatch"
    assert built == []
    assert holder_run_calls(fake, 1) == []


def test_gates_are_read_before_the_holder_run(backend, fake, worktree):
    vm = new_slot(backend, worktree)
    backend.ensure_gateway(vm)
    subs = [(c["sub"], c["argv"]) for c in fake.calls()]
    run_at = next(i for i, (s, a) in enumerate(subs) if s == "run" and NAME in a)
    before = subs[:run_at]
    created = max(i for i, (s, _) in enumerate(before) if s in ("network create",
                                                                 "volume create"))
    after_create = [s for s, _ in before[created + 1:]]
    assert "image inspect" in after_create, "the image digest was not checked for the holder"
    assert "network inspect" in after_create, "the network was not checked for the holder"


def test_a_stopped_owned_holder_with_a_bad_image_is_not_rerun(backend, fake, worktree):
    vm = new_slot(backend, worktree)
    seed(fake, 1, state="stopped", labels={LABEL_KEY: "1"}, image=vm.image_tag)
    fake.add_image(TAG, OTHER)
    with pytest.raises(IsolationError) as err:
        backend.ensure_gateway(vm)
    assert err.value.reason == "image_digest_mismatch"
    assert holder_run_calls(fake, 1) == []
    held = container(fake, NAME)
    assert held is None or held["state"] != "running"


# --- item 3: non-zero run leaving our labelled holder not running --------------------------


@pytest.mark.parametrize("left", ["stopped", "created"])
def test_nonzero_run_leaving_our_holder_not_running_removes_it(
        backend, fake, worktree, on_holder_run, left):
    vm = new_slot(backend, worktree)

    def hook(real, argv, kw):
        real(argv, **kw)
        data = fake.state_json()
        data["containers"][NAME]["state"] = left
        fake.save_state(data)
        return 1, b"", b"simulated: created, failed to start"

    on_holder_run(backend, 1, hook)
    with pytest.raises(IsolationError) as err:
        backend.ensure_gateway(vm)
    assert err.value.reason == "holder_failed"
    assert container(fake, NAME) is None


def test_nonzero_run_on_a_foreign_stopped_container_is_still_a_conflict(
        backend, fake, worktree):
    """Guard: item 3 is only for our own label."""
    vm = new_slot(backend, worktree)
    seed(fake, 1, state="stopped", labels=None)
    with pytest.raises(IsolationError) as err:
        backend.ensure_gateway(vm)
    assert err.value.reason == "holder_conflict"
    assert destructive_calls(fake, NAME) == []


# --- item 4a: container inspect must be a JSON list -----------------------------------------


BARE = [
    pytest.param({"configuration": {"id": NAME, "labels": {LABEL_KEY: "1"}},
                  "id": NAME, "status": {"state": "running"}}, id="bare-labelled-running"),
    pytest.param({"configuration": {"labels": {LABEL_KEY: "1"}}, "status": "running"},
                 id="bare-legacy-string"),
]


@pytest.mark.parametrize("row", BARE)
def test_bare_object_inspect_is_never_a_running_owned_holder(
        backend, fake, worktree, on_holder_inspect, row):
    """A bare object is not the list the CLI prints: the pre-check does not adopt on it, and a
    holder that never reads as running (as a list row) ends in holder_failed, removed."""
    vm = new_slot(backend, worktree)

    def hook(real, argv, kw, n):
        return 0, json.dumps(row).encode(), b""

    on_holder_inspect(backend, 1, hook)
    with pytest.raises(IsolationError) as err:
        backend.ensure_gateway(vm)
    assert err.value.reason == "holder_failed"
    assert len(holder_run_calls(fake, 1)) == 1, "a bare object was adopted as a holder"
    assert container(fake, NAME) is None


# --- item 4b: cancellation is re-checked after the per-name lock ---------------------------


def test_cancel_while_waiting_for_the_holder_lock_stops_the_waiter(
        backend, fake, worktree, monkeypatch):
    """Caller A holds the slot's holder lock (blocked in its pre-check inspect). Caller B has
    passed the entry cancellation check and waits for the lock. cancel() lands. B must raise
    `cancelled` and must not run, adopt or remove anything."""
    vm = new_slot(backend, worktree)
    real_cli = backend._run_cli
    real_check = backend._check_cancelled
    a_in, release, b_checked = threading.Event(), threading.Event(), threading.Event()
    names: dict[int, str] = {}
    b_cli_after_cancel: list[list[str]] = []
    cancelled = threading.Event()

    def cli(argv, **kw):
        argv = list(argv)
        who = names.get(threading.get_ident())
        if who == "A" and argv[:1] == ["inspect"] and argv[-1] == NAME and not a_in.is_set():
            a_in.set()
            assert release.wait(30)
        if who == "B" and cancelled.is_set():
            b_cli_after_cancel.append(argv)
        return real_cli(argv, **kw)

    def check():
        if names.get(threading.get_ident()) == "B":
            b_checked.set()
        return real_check()

    monkeypatch.setattr(backend, "_run_cli", cli)
    monkeypatch.setattr(backend, "_check_cancelled", check)
    results: dict[str, BaseException | None] = {}

    def go(who):
        names[threading.get_ident()] = who
        try:
            backend.ensure_gateway(vm)
            results[who] = None
        except BaseException as exc:  # noqa: BLE001 - inspected below
            results[who] = exc

    a = threading.Thread(target=go, args=("A",))
    a.start()
    assert a_in.wait(30), "caller A never reached its holder inspect"
    b = threading.Thread(target=go, args=("B",))
    b.start()
    assert b_checked.wait(30), "caller B never reached the cancellation check"
    b.join(timeout=0.5)
    assert b.is_alive(), "caller B did not wait for the holder lock"
    backend.cancel()
    cancelled.set()
    release.set()
    a.join(timeout=60)
    b.join(timeout=60)
    assert not a.is_alive() and not b.is_alive()
    exc = results.get("B")
    assert isinstance(exc, IsolationError) and exc.reason == "cancelled", repr(exc)
    assert [x for x in b_cli_after_cancel if x[:1] in (["run"], ["rm"], ["kill"], ["stop"])] == []
