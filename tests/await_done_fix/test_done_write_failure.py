"""AWAIT-DONE-FIX 3 and 5: done-file permissions, and write failures that must not hurt the run."""

from __future__ import annotations

import os
import pathlib
import stat

from subagent import runs as runs_module


def test_done_dir_is_0700_and_file_is_0600_under_a_permissive_umask(harness, tmp_path):
    old = os.umask(0o022)
    try:
        out = harness.delegate(tmp_path)
    finally:
        os.umask(old)
    assert out["state"] == "completed"
    assert stat.S_IMODE(harness.done_dir.stat().st_mode) == 0o700
    assert stat.S_IMODE(harness.done_path(out["run_id"]).stat().st_mode) == 0o600


def test_failed_replace_keeps_run_state_and_leaves_no_tmp(harness, tmp_path, monkeypatch):
    real = os.replace

    def boom(src, dst, *a, **k):
        if str(dst).endswith(".json") and "done" in str(dst):
            raise OSError("disk full")
        return real(src, dst, *a, **k)

    monkeypatch.setattr(runs_module.os, "replace", boom)
    out = harness.delegate(tmp_path)  # must not raise
    assert out["state"] == "completed"
    again = harness.await_run(out["run_id"], wait_seconds=5)
    assert again["state"] == "completed"
    leftovers = [p.name for p in harness.done_dir.iterdir()] if harness.done_dir.exists() else []
    assert leftovers == [], leftovers


def test_resolve_error_on_session_root_keeps_run_state(harness, tmp_path, monkeypatch):
    root = str(harness.settings.session_root)
    real = pathlib.Path.resolve
    armed = {"on": False}

    def resolve(self, *a, **k):
        if armed["on"] and str(self) == root:
            raise RuntimeError("Symlink loop")
        return real(self, *a, **k)

    monkeypatch.setattr(pathlib.Path, "resolve", resolve)
    harness.events = lambda: (armed.update(on=True), _ok())[1]
    try:
        out = harness.delegate(tmp_path)  # must not raise
        assert out["state"] == "completed"
        again = harness.await_run(out["run_id"], wait_seconds=5)
        assert again["state"] == "completed"
    finally:
        armed["on"] = False
    assert not list(harness.done_dir.glob("*.tmp")) if harness.done_dir.exists() else True


def _ok():
    from ..test_runs import _result

    return _result("done")
