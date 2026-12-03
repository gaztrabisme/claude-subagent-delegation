"""copy_out has a hard byte cap, streamed to disk, counted at apparent size."""

from __future__ import annotations

import resource
import sys
import time

import pytest

from subagent import staging
from subagent.telemetry.trace import Trace
from subagent.vm import IsolationError

from .conftest import new_slot

MIB = 1 << 20


def make(make_backend, worktree, cap, **over):
    b = make_backend(copy_out_max_bytes=cap, **over)
    vm = new_slot(b, worktree)
    b.copy_in(vm)
    return b, vm


def snapshot(root):
    return {str(p.relative_to(root)): (p.read_text() if p.is_file() else None)
            for p in sorted(root.rglob("*"))}


def maxrss_bytes():
    value = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    return value if sys.platform == "darwin" else value * 1024


def clean_after_abort(fake, cfg_state_dir):
    assert fake.state_json()["containers"] == {}, "the helper must be removed"
    left = sorted(cfg_state_dir.rglob("*")) if cfg_state_dir.exists() else []
    assert left == [], "no host staging copy may remain"


def test_a_sparse_file_counts_at_its_apparent_size_and_nothing_is_applied(
        make_backend, fake, worktree, tmp_path):
    b, vm = make(make_backend, worktree, MIB)
    vol = fake.volume_dir(vm.volume)
    (vol / "src" / "a.py").write_text("print('legit change')\n")
    with open(vol / "src" / "big.bin", "wb") as handle:
        handle.truncate(5 * MIB)
    before = snapshot(worktree)
    with pytest.raises(IsolationError) as err:
        b.copy_out(vm, allowed_write_paths=["src/**"])
    assert err.value.reason == "copy_out_too_large"
    assert snapshot(worktree) == before
    clean_after_abort(fake, tmp_path / "vmstate")


def test_many_small_files_that_add_up_past_the_cap_abort(make_backend, fake, worktree, tmp_path):
    b, vm = make(make_backend, worktree, MIB)
    vol = fake.volume_dir(vm.volume)
    for i in range(3):
        (vol / "src" / f"part{i}.bin").write_bytes(b"x" * (600 * 1024))
    before = snapshot(worktree)
    with pytest.raises(IsolationError) as err:
        b.copy_out(vm, allowed_write_paths=["src/**"])
    assert err.value.reason == "copy_out_too_large"
    assert snapshot(worktree) == before
    clean_after_abort(fake, tmp_path / "vmstate")


def test_a_result_under_the_cap_is_applied(make_backend, fake, worktree):
    b, vm = make(make_backend, worktree, MIB)
    vol = fake.volume_dir(vm.volume)
    (vol / "src" / "small.bin").write_bytes(b"x" * (300 * 1024))
    report = b.copy_out(vm, allowed_write_paths=["src/**"])
    assert "src/small.bin" in report.applied
    assert (worktree / "src" / "small.bin").stat().st_size == 300 * 1024


def test_an_endless_stream_is_cut_at_the_cap_and_never_held_in_memory(
        make_backend, fake, worktree, tmp_path):
    b, vm = make(make_backend, worktree, MIB)
    fake.scenario(stream_zero_bytes=200 * MIB)
    before_rss = maxrss_bytes()
    start = time.monotonic()
    with pytest.raises(IsolationError) as err:
        b.copy_out(vm, allowed_write_paths=["src/**"])
    assert err.value.reason == "copy_out_too_large"
    assert time.monotonic() - start < 60
    assert maxrss_bytes() - before_rss < 80 * MIB
    clean_after_abort(fake, tmp_path / "vmstate")


def test_one_oversized_member_is_refused_by_name_even_under_the_total_cap(
        make_backend, fake, worktree):
    b, vm = make(make_backend, worktree, 64 * MIB)
    vol = fake.volume_dir(vm.volume)
    (vol / "src" / "a.py").write_text("print('changed')\n")
    with open(vol / "src" / "big.bin", "wb") as handle:
        handle.truncate(staging.DEFAULT_MAX_FILE_BYTES + 1)
    report = b.copy_out(vm, allowed_write_paths=["src/**"])
    assert report.refused.get("src/big.bin")
    assert not (worktree / "src" / "big.bin").exists()
    assert (worktree / "src" / "a.py").read_text() == "print('changed')\n"


def test_the_abort_is_traced_with_its_reason(make_backend, fake, worktree, tmp_path):
    path = tmp_path / "trace.jsonl"
    b = make_backend(trace=Trace(path), copy_out_max_bytes=MIB)
    vm = new_slot(b, worktree)
    b.copy_in(vm)
    with open(fake.volume_dir(vm.volume) / "src" / "big.bin", "wb") as handle:
        handle.truncate(5 * MIB)
    with pytest.raises(IsolationError):
        b.copy_out(vm, allowed_write_paths=["src/**"])
    import json

    rec = [json.loads(line) for line in path.read_text().splitlines()
           if json.loads(line).get("op") == "copy_out"][-1]
    assert (rec["outcome"], rec["reason"]) == ("error", "copy_out_too_large")
