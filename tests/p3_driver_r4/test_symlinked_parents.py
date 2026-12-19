"""A worker-made symlink above a protected file cannot hide the restored locked test
(REVIEW-P3-claude-r3 NOTE 1). Real /usr/bin/tar; the protected pattern names the file only, so
the ancestors are unmatched.
"""

from __future__ import annotations

import os

import pytest

from subagent.runs import COMPLETED, FAILED, Registry
from subagent.telemetry.trace import Trace
from subagent.vm import AppleContainerBackend, IsolationError
from tests.conftest import git_add_all
from tests.p2_isolation.conftest import new_slot
from tests.p3_driver.conftest import LANE, wait

from .conftest import needs_real_tar

LOCKED = "def test_a():\n    assert False\n"
DEEP = "deep/sub/spec_lock.py"


@pytest.fixture
def host(worktree):
    (worktree / "tests" / "test_a.py").write_text(LOCKED)
    (worktree / "deep" / "sub").mkdir(parents=True)
    (worktree / DEEP).write_text("def test_deep():\n    assert False\n")
    git_add_all(worktree)
    return worktree


@pytest.fixture
def outside(tmp_path):
    path = tmp_path / "outside"
    path.mkdir()
    return path


def clear(path):
    """Remove a file, a symlink or a directory tree, leaving nothing at `path`."""
    if path.is_symlink() or path.is_file():
        path.unlink()
        return
    for entry in sorted(path.rglob("*"), key=lambda p: len(p.parts), reverse=True):
        if entry.is_dir() and not entry.is_symlink():
            entry.rmdir()
        else:
            entry.unlink()
    path.rmdir()


def to_outside(vol, outside, parent):
    clear(vol / parent)
    os.symlink(outside, vol / parent)


def to_inside(vol, outside, parent):
    clear(vol / parent)
    os.symlink("src", vol / parent)


def to_file(vol, outside, parent):
    clear(vol / parent)
    (vol / parent).write_text("not a directory\n")


KINDS = [to_outside, to_inside, to_file]
CASES = [("tests", "tests/test_a.py"), ("deep", DEEP), ("deep/sub", DEEP)]


def assert_real_path(vol, rel, host_root):
    node = vol
    for part in rel.split("/")[:-1]:
        node = node / part
        assert node.is_dir() and not node.is_symlink(), f"{node} is not a real directory"
    leaf = vol / rel
    assert leaf.is_file() and not leaf.is_symlink()
    assert leaf.read_bytes() == (host_root / rel).read_bytes()


@needs_real_tar
@pytest.mark.parametrize("kind", KINDS, ids=lambda k: k.__name__)
@pytest.mark.parametrize("parent, rel", CASES, ids=["tests", "deep", "deep-sub"])
def test_restore_puts_the_locked_file_at_its_real_path_or_fails_closed(
    make_cfg, fake, host, outside, kind, parent, rel
):
    fake.scenario(tar_style="real")
    backend = AppleContainerBackend(make_cfg())
    vm = new_slot(backend, host)
    backend.copy_in(vm)
    vol = fake.volume_dir(vm.volume)
    kind(vol, outside, parent)
    try:
        backend.restore_protected(vm, [rel])
    except IsolationError as exc:
        assert exc.reason == "protected_unrestorable", exc.reason
    else:
        assert_real_path(vol, rel, host)
    assert list(outside.iterdir()) == [], "the restore wrote through the symlink"
    assert not (vol / "src" / "test_a.py").exists()
    assert not (vol / "src" / "spec_lock.py").exists()
    backend.destroy(vm)


def go(tmp_path, settings, worktree, verification):
    reg = Registry(settings, start_reaper=False, trace=Trace(tmp_path / "trace.jsonl"))
    try:
        agent = reg.create_agent("p3", worktree, provider=LANE)
        return wait(agent.delegate("do it", verification))
    finally:
        reg.shutdown()


@needs_real_tar
@pytest.mark.parametrize("how", ["outside", "inside", "file"])
def test_a_run_never_verifies_without_the_locked_tests(
    make_lane_settings, lane_env, tmp_path, host, outside, how
):
    target = {"outside": str(outside), "inside": "src", "file": None}[how]
    swap = "rm -r deep\n" + (f"ln -s {target} deep\n" if target else "echo x > deep\n")
    script = tmp_path / "worker.sh"
    script.write_text("mkdir -p src\necho 'VALUE = 42' > src/new.py\n" + swap)
    lane_env.scenario(claude_script=str(script), tar_style="real")
    # Outside the detected test globs, so only this pattern protects it, and `deep` is no match.
    settings = make_lane_settings(loop={"extra_protected": [DEEP]})
    # Passes only if verify sees the host's locked, failing file at its real path.
    run = go(tmp_path, settings, host,
             "test ! -L deep && test -d deep/sub && grep -q 'assert False' " + DEEP)
    verified = lane_env.named_runs("subagent-verify-")
    if verified:
        assert run.state == COMPLETED, (run.state, run.error, run.verification_result)
    else:
        assert run.state == FAILED
        assert "protected_unrestorable" in str(run.error), run.error
    assert (host / DEEP).read_text() == "def test_deep():\n    assert False\n"
    assert not (host / "deep").is_symlink()
    assert list(outside.iterdir()) == []
    assert lane_env.resources() == {"networks": [], "volumes": [], "containers": []}
