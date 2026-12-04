"""N3c: the gate's scrub must not rewrite shared files (fake sentinels only; nothing real starts)."""

from __future__ import annotations

import contextlib
import os
import stat

from ..n3._common import Shim, make_gate, setup_env

KEY = "GATE_N3C_KEY"
VAL = "n3c-sentinel-9f8e7d6c5b4a"


def _gate(tmp_path, monkeypatch, tag):
    setup_env(tmp_path, monkeypatch, {KEY: VAL})
    shim = Shim()
    mod, gate = make_gate(tmp_path, monkeypatch, "real", shim, tag)
    gate.secrets = [VAL]
    gate.audit_log.write_text(f'{{"type":"x","v":"{VAL}"}}\n')
    return mod, gate


def test_outside_trace_never_modified_and_reported_as_leak(tmp_path, monkeypatch, capsys):
    _, gate = _gate(tmp_path, monkeypatch, "out")
    trace = tmp_path / "shared_trace.jsonl"  # outside the run dir; other sessions append here
    trace.write_text(f'{{"error":"{VAL}"}}\n')
    os.chmod(trace, 0o640)
    before = (os.stat(trace).st_ino, trace.read_bytes(), stat.S_IMODE(os.stat(trace).st_mode))
    rc = gate.report(trace)
    st = os.stat(trace)
    assert (st.st_ino, trace.read_bytes(), stat.S_IMODE(st.st_mode)) == before, \
        "a trace outside the run dir was rewritten"
    out = capsys.readouterr()
    text = out.out + out.err
    assert VAL not in text, "the key value was printed"
    assert rc != 0 or any("FAIL" in ln and trace.name in ln for ln in text.splitlines()), \
        "no leak failure recorded for the unscrubbable shared trace"


def test_run_dir_file_still_scrubbed(tmp_path, monkeypatch):
    _, gate = _gate(tmp_path, monkeypatch, "in")
    trace = gate.run_dir / "fake_trace.jsonl"
    trace.write_text(f'{{"error":"{VAL}"}}\n')
    gate.report(trace)
    assert VAL.encode() not in gate.audit_log.read_bytes()
    assert VAL.encode() not in trace.read_bytes()


def test_scrub_temp_is_0600_and_does_not_follow_symlink(tmp_path, monkeypatch):
    mod, gate = _gate(tmp_path, monkeypatch, "sym")
    victim = tmp_path / "victim.txt"
    victim.write_text("untouched")
    (gate.run_dir / "audit.jsonl.scrub").symlink_to(victim)
    seen = []
    real_replace = os.replace

    def spy(src, dst, *a, **k):
        seen.append(stat.S_IMODE(os.lstat(src).st_mode))
        return real_replace(src, dst, *a, **k)
    monkeypatch.setattr(os, "replace", spy)
    old = os.umask(0o022)
    try:
        with contextlib.suppress(OSError):  # refusing is acceptable
            gate.scrub_file(gate.audit_log)
    finally:
        os.umask(old)
    assert victim.read_text() == "untouched", "the scrub followed a planted symlink"
    assert all(m == 0o600 for m in seen), f"scrub temp mode(s) {[oct(m) for m in seen]}"


def test_scrub_runs_only_after_shutdown_completed(tmp_path, monkeypatch):
    mod, gate = _gate(tmp_path, monkeypatch, "order")
    # The bar is lifted only to exercise the post-bar paths; tests/graph_gate/n3port pins the default.
    monkeypatch.setattr(mod, "real_barred", lambda cfg: False)
    order = []

    def boom(*a, **k):
        raise RuntimeError("stop early")
    monkeypatch.setattr(gate, "start_server", boom)
    monkeypatch.setattr(gate, "shutdown", lambda: order.append("shutdown-done"))
    monkeypatch.setattr(gate, "scrub_file", lambda p: order.append(f"scrub:{p.name}"))
    gate.run()
    scrubs = [i for i, o in enumerate(order) if o.startswith("scrub:")]
    assert "shutdown-done" in order
    assert all(i > order.index("shutdown-done") for i in scrubs), order
