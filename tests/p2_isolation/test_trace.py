"""One additive trace kind, `vm`, written for every backend call."""

from __future__ import annotations

import json

import pytest

from subagent.telemetry.trace import KINDS, Trace
from subagent.vm import SpawnRefused

from ..test_trace_schema import REQUIRED, problems
from .conftest import GOOD, HOST_SECRETS, OTHER, TAG, TOKEN

VM_FIELDS = {"op", "slot", "outcome", "reason", "network", "volume", "image", "image_digest",
             "elapsed_seconds"}


@pytest.fixture
def trace_path(tmp_path):
    return tmp_path / "trace.jsonl"


@pytest.fixture
def tb(make_backend, trace_path):
    return make_backend(trace=Trace(trace_path))


def records(path):
    return [json.loads(line) for line in path.read_text().splitlines()]


def test_vm_is_a_registered_additive_trace_kind():
    assert "vm" in KINDS
    assert REQUIRED["vm"] >= VM_FIELDS


def test_full_lifecycle_writes_one_record_per_call_in_order(tb, trace_path, worktree, fake):
    vm = tb.create(1, worktree, slot_token=TOKEN)
    tb.copy_in(vm)
    tb.run(vm, ["true"])
    tb.verify(vm, ["true"])
    tb.copy_out(vm, allowed_write_paths=["src/**"])
    tb.destroy(vm)
    ops = [r["op"] for r in records(trace_path) if r["kind"] == "vm"]
    wanted = ["create", "copy_in", "gate", "run", "gate", "verify", "copy_out", "destroy"]
    it = iter(ops)
    assert all(step in it for step in wanted), ops
    for record in records(trace_path):
        assert problems(record) == []


def test_records_name_the_slot_resources_and_the_image(tb, trace_path, worktree):
    vm = tb.create(2, worktree, slot_token=TOKEN)
    tb.run(vm, ["true"])
    run = next(r for r in records(trace_path) if r["op"] == "run")
    assert (run["slot"], run["outcome"], run["reason"]) == (2, "ok", None)
    assert (run["network"], run["volume"]) == ("subagent-net-2", "subagent-vol-2")
    assert (run["image"], run["image_digest"]) == (TAG, GOOD)
    assert run["elapsed_seconds"] >= 0


def test_a_refused_spawn_is_traced_with_its_reason(tb, trace_path, worktree, fake):
    vm = tb.create(1, worktree, slot_token=TOKEN)
    fake.scenario(image_digest={TAG: OTHER})
    with pytest.raises(SpawnRefused):
        tb.run(vm, ["true"])
    gate = [r for r in records(trace_path) if r["op"] == "gate"][-1]
    assert (gate["outcome"], gate["reason"]) == ("refused", "image_digest_mismatch")
    assert not [r for r in records(trace_path) if r["op"] == "run"
                and r["outcome"] == "ok"]


def test_nonzero_worker_exit_is_ok_for_the_backend_but_the_code_is_recorded(
        tb, trace_path, worktree, fake):
    fake.scenario(run_exit=9)
    vm = tb.create(1, worktree, slot_token=TOKEN)
    tb.run(vm, ["false"])
    run = next(r for r in records(trace_path) if r["op"] == "run")
    assert run["outcome"] == "ok" and run["exit_code"] == 9


def test_trace_never_holds_the_slot_token_or_a_host_secret(tb, trace_path, worktree):
    vm = tb.create(1, worktree, slot_token=TOKEN)
    tb.run(vm, ["true"], env={"PLAIN": "v"})
    tb.destroy(vm)
    text = trace_path.read_text()
    assert TOKEN not in text
    for value in HOST_SECRETS.values():
        assert value not in text


def test_a_backend_without_a_trace_still_works(backend, worktree):
    vm = backend.create(1, worktree, slot_token=TOKEN)
    backend.run(vm, ["true"])
    backend.destroy(vm)


def test_a_trace_that_cannot_write_never_fails_a_call(make_backend, worktree, tmp_path):
    blocked = tmp_path / "file-not-dir"
    blocked.write_text("x")
    b = make_backend(trace=Trace(blocked / "trace.jsonl"))
    vm = b.create(1, worktree, slot_token=TOKEN)
    b.destroy(vm)
