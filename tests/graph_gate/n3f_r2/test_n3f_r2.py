"""N3f round 2: the blocking findings of REVIEW-N3f-deepseek and REVIEW-N3f-neon (spec: SPEC.md).

Real mode stays barred; the gate objects are only constructed and report() is driven with the recording Shim."""
from __future__ import annotations

import builtins
import hashlib
import io
import json
import os
import sys
from pathlib import Path

import pytest

from ..n1b._util import ORCH
from ..n1b._util import load as load_script
from ..n3._common import Shim, config_text, make_gate, setup_env

SCRIPTS = ORCH.parent
KEY = "N3F2_KEY"
KEYVAL = "n3f2-key-value-5c6d7e8f"
VAL = "n3f2-secret-9a8b7c6d5e4f"
LIT_A, LIT_B = "n3f2-literal-A-1a2b3c4d", "n3f2-literal-B-5e6f7a8b"


def _fresh(monkeypatch, name: str, tag: str):
    for mod in ("gate_common", "gate_dispatch", "gate_activities", "gate_ledger"):
        monkeypatch.delitem(sys.modules, mod, raising=False)
    return load_script(SCRIPTS / f"{name}.py", f"{name}_n3f2_{tag}")


def _provider(name: str, literal: str) -> str:
    return (f'\n[providers.{name}]\ndriver = "claude"\nbase_url = "http://127.0.0.1:1"\nmodel = "m"\n'
            f'api_key = "{literal}"\n')


# ---- a file that changes between its first read and the next (any way of reading it) --------------------------


class ChangingFile:
    """Wraps io.open, builtins.open and os.open: the first read of `target` sees the file as it is; the second
    and every later read first finds `later` written into it. `reads` counts the read opens."""

    def __init__(self, target: Path, later: str):
        self.target = os.path.abspath(target)
        self.later = later
        self.reads = 0
        self._io_open, self._os_open = io.open, os.open

    def _is_target_read(self, path, write: bool) -> bool:
        if isinstance(path, int) or write:
            return False
        try:
            return os.path.abspath(os.fsdecode(os.fspath(path))) == self.target
        except TypeError:
            return False

    def _before_read(self):
        self.reads += 1
        if self.reads == 2:
            fd = self._os_open(self.target, os.O_WRONLY | os.O_TRUNC)
            with os.fdopen(fd, "w") as handle:
                handle.write(self.later)

    def install(self, monkeypatch):
        def fake_open(file, mode="r", *a, **k):
            if self._is_target_read(file, any(c in mode for c in "wax+")):
                self._before_read()
            return self._io_open(file, mode, *a, **k)

        def fake_os_open(path, flags, *a, **k):
            if self._is_target_read(path, bool(flags & (os.O_WRONLY | os.O_RDWR))):
                self._before_read()
            return self._os_open(path, flags, *a, **k)

        monkeypatch.setattr(io, "open", fake_open)
        monkeypatch.setattr(builtins, "open", fake_open)
        monkeypatch.setattr(os, "open", fake_os_open)


def _digest_for(cfg: dict, target: Path):
    table = cfg.get("config_sha256") or {}
    for key, value in table.items():
        if Path(key) == target:
            return value
    pytest.fail(f"config.json holds no digest for {target.name}: {sorted(table)}")


def _config_files(tmp_path, monkeypatch, base_extra: str):
    setup_env(tmp_path, monkeypatch, {KEY: KEYVAL})
    cfg_file = tmp_path / "cfg.toml"
    cfg_file.write_text(config_text([KEY]) + base_extra)
    return cfg_file


# ---- 1. one snapshot for hash and parse (DeepSeek B1, Neon B1) ----------------------------------------------


def test_orchestrator_secrets_and_recorded_digest_come_from_the_same_bytes(tmp_path, monkeypatch):
    cfg_file = _config_files(tmp_path, monkeypatch, _provider("lita", LIT_A))
    later = cfg_file.read_text().replace(LIT_A, LIT_B).replace("lita", "litb")
    watcher = ChangingFile(cfg_file, later)
    watcher.install(monkeypatch)
    monkeypatch.delenv("GATE_CONFIG", raising=False)
    _mod, gate = make_gate(tmp_path, monkeypatch, "real", Shim(), "s1")
    monkeypatch.undo()  # the wrappers off before the file is read back
    assert watcher.reads >= 1, "the config file was never read (the check would be vacuous)"
    # this Gate's own config.json, not the process environment (another live Gate may own GATE_CONFIG)
    cfg = json.loads((gate.run_dir / "config.json").read_text())
    digest = _digest_for(cfg, cfg_file)
    first = hashlib.sha256(cfg_file.read_text().replace(LIT_B, LIT_A).replace("litb", "lita").encode()).hexdigest()
    second = hashlib.sha256(later.encode()).hexdigest()
    assert digest in (first, second), "the recorded digest is of neither version of the file"
    held = LIT_A if digest == first else LIT_B
    assert held in gate.secrets, ("the digest in config.json is of a file whose literal key the orchestrator "
                                  "does not redact: hash and parse read different bytes")


def _gate_cfg(tmp_path, monkeypatch, tag, base_extra=""):
    cfg_file = _config_files(tmp_path, monkeypatch, base_extra)
    monkeypatch.delenv("GATE_CONFIG", raising=False)
    _mod, gate = make_gate(tmp_path, monkeypatch, "real", Shim(), tag)
    cfg = json.loads((gate.run_dir / "config.json").read_text())  # TCR-N3f-3: the Gate's own file
    return cfg_file, gate, cfg


def _stub_registry(monkeypatch):
    from subagent import runs
    from subagent.guard import supervisor

    class Reg:
        def __init__(self, settings):
            self.settings = settings
            self.trace = None

        def shutdown(self):
            pass

    class Sup:
        def __init__(self, *a, **k):
            pass

        def cleanup(self):
            pass

    monkeypatch.setattr(runs, "Registry", Reg)
    monkeypatch.setattr(supervisor, "Supervisor", Sup)


def test_dispatcher_does_not_load_a_file_it_did_not_hash(tmp_path, monkeypatch):
    cfg_file, _gate, cfg = _gate_cfg(tmp_path, monkeypatch, "d1")
    _stub_registry(monkeypatch)
    disp = _fresh(monkeypatch, "gate_dispatch", "d1")
    later = cfg_file.read_text() + _provider("sneak", LIT_B)
    watcher = ChangingFile(cfg_file, later)
    watcher.install(monkeypatch)
    try:
        dispatcher = disp.RealDispatcher(cfg)
    except Exception:  # noqa: BLE001 - a refusal is correct; the type is the builder's choice
        return
    finally:
        monkeypatch.undo()
    assert "sneak" not in dispatcher.settings.providers, (
        "the dispatcher checked one read of the config file and built its settings from another")


def test_dispatcher_refuses_a_path_recorded_missing_that_now_exists(tmp_path, monkeypatch):
    _cfg_file, _gate, cfg = _gate_cfg(tmp_path, monkeypatch, "d2")
    _stub_registry(monkeypatch)
    disp = _fresh(monkeypatch, "gate_dispatch", "d2")
    user = next(Path(p) for p in cfg["config_paths"] if not Path(p).exists())
    user.parent.mkdir(parents=True, exist_ok=True)
    user.write_text(_provider("late", LIT_B))
    with pytest.raises(Exception):  # noqa: B017,PT011
        disp.RealDispatcher(cfg)


def test_dispatcher_never_accepts_none_as_the_digest_of_a_missing_file(tmp_path, monkeypatch):
    _cfg_file, _gate, cfg = _gate_cfg(tmp_path, monkeypatch, "d3")
    _stub_registry(monkeypatch)
    disp = _fresh(monkeypatch, "gate_dispatch", "d3")
    ghost = str(tmp_path / "never-existed.toml")
    cfg = {**cfg, "config_paths": [*cfg["config_paths"], ghost],
           "config_sha256": {**cfg["config_sha256"], ghost: None}}
    with pytest.raises(Exception):  # noqa: B017,PT011
        disp.RealDispatcher(cfg)


@pytest.mark.parametrize("shape", ["field_absent", "field_empty", "one_path_uncovered"])
def test_every_config_path_must_have_a_digest(tmp_path, monkeypatch, shape):
    cfg_file, _gate, cfg = _gate_cfg(tmp_path, monkeypatch, f"d4{shape}")
    _stub_registry(monkeypatch)
    disp = _fresh(monkeypatch, "gate_dispatch", f"d4{shape}")
    existing = [p for p in cfg["config_paths"] if Path(p).is_file()]
    assert existing
    bad = dict(cfg)
    if shape == "field_absent":
        bad.pop("config_sha256", None)
    elif shape == "field_empty":
        bad["config_sha256"] = {}
    else:
        bad["config_sha256"] = {k: v for k, v in cfg["config_sha256"].items() if k != existing[0]}
    with pytest.raises(Exception):  # noqa: B017,PT011
        disp.RealDispatcher(bad)


def test_worker_side_literals_are_not_read_from_an_unverified_file(tmp_path, monkeypatch):
    """gate_common's _config_literals loads config_paths for the worker's redactor: a changed file is refused
    (fail closed), never silently read."""
    cfg_file, gate, cfg = _gate_cfg(tmp_path, monkeypatch, "c1")
    cfg_file.write_text(cfg_file.read_text() + _provider("late", LIT_B))
    # TCR-N3f-3: this test plays the worker, whose GATE_CONFIG is the Gate's own file (a Gate no longer sets the parent's)
    monkeypatch.setenv("GATE_CONFIG", str(gate.run_dir / "config.json"))
    monkeypatch.setenv("GATE_AUDIT_LOG", str(tmp_path / "w-audit.jsonl"))
    common = _fresh(monkeypatch, "gate_common", "c1")
    with pytest.raises(Exception):  # noqa: B017,PT011
        common.secret_values()
    assert cfg["config_sha256"]


# ---- 2. the scan skip filter (DeepSeek B2, Neon B3) ----------------------------------------------------------


def _scan_gate(tmp_path, monkeypatch, tag):
    setup_env(tmp_path, monkeypatch, {KEY: VAL})
    _mod, gate = make_gate(tmp_path, monkeypatch, "real", Shim(), tag)
    gate.audit_log.write_text('{"type":"x"}\n')
    trace = gate.run_dir / "fake_trace.jsonl"
    trace.write_text("{}\n")
    return gate, trace


def _handled(path: Path, text: str) -> bool:
    """The value is gone from the file, or the output names the file."""
    return VAL.encode() not in path.read_bytes() or path.name in text


@pytest.mark.parametrize("rel", ["leak.scrub", "workspaces/w1/leak.scrub", "temporal.db.bak",
                                 "ledger.sqlite3.notes", "workspaces/w1/ledger.sqlite3",
                                 "workspaces/w1/temporal.db", "temporal.db.txt"])
def test_only_the_exact_databases_at_the_run_dir_root_are_skipped(tmp_path, monkeypatch, capsys, rel):
    gate, trace = _scan_gate(tmp_path, monkeypatch, "f1")
    path = gate.run_dir / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f"carried {VAL}\n")
    rc = gate.report(trace)
    text = "".join(capsys.readouterr())
    assert rc != 0, f"report() passed with a key value in {rel}"
    assert _handled(path, text), f"{rel} still holds the value and was not reported"
    assert VAL not in text


@pytest.mark.parametrize("name", ["ledger.sqlite3", "ledger.sqlite3-wal", "ledger.sqlite3-shm",
                                  "ledger.sqlite3-journal", "temporal.db", "temporal.db-wal",
                                  "temporal.db-shm", "temporal.db-journal"])
def test_the_databases_and_their_sidecars_at_the_root_are_skipped(tmp_path, monkeypatch, capsys, name):
    gate, trace = _scan_gate(tmp_path, monkeypatch, "f2")
    path = gate.run_dir / name
    blob = b"SQLite format 3\0" + VAL.encode() + b"\0"
    path.write_bytes(blob)
    rc = gate.report(trace)
    capsys.readouterr()
    assert rc == 0, f"report() failed on {name}"
    assert path.read_bytes() == blob


def test_the_scrub_temp_cannot_clobber_an_existing_file(tmp_path, monkeypatch, capsys):
    gate, trace = _scan_gate(tmp_path, monkeypatch, "f3")
    target = gate.run_dir / "out.log"
    target.write_text(f"leaked {VAL}\n")
    bystander = gate.run_dir / "out.log.scrub"
    bystander.write_text("keep me\n")
    gate.report(trace)
    capsys.readouterr()
    assert bystander.exists() and bystander.read_text() == "keep me\n", \
        "scrubbing out.log destroyed the existing file out.log.scrub"
    assert VAL not in target.read_text()


def test_the_scrub_temp_name_is_not_predictable(tmp_path, monkeypatch, capsys):
    gate, trace = _scan_gate(tmp_path, monkeypatch, "f4")
    (gate.run_dir / "out.log").write_text(f"leaked {VAL}\n")
    created: list[str] = []
    real = os.open

    def spy(path, flags, *a, **k):
        if flags & os.O_CREAT:
            created.append(os.path.basename(os.fsdecode(path)))
        return real(path, flags, *a, **k)

    monkeypatch.setattr(os, "open", spy)
    gate.report(trace)
    capsys.readouterr()
    assert "out.log.scrub" not in created and "out.log.tmp" not in created, created


# ---- 3. no link is followed in the scan (DeepSeek NB4, Neon B2) ---------------------------------------------


class FollowSpy:
    """Records every open that goes through a symlink without O_NOFOLLOW (a read that follows a link)."""

    def __init__(self):
        self.followed: list[str] = []
        self._io_open, self._os_open = io.open, os.open

    def _check(self, path, nofollow: bool, dir_fd):
        if isinstance(path, int) or nofollow or dir_fd is not None:
            return
        try:
            p = os.fsdecode(os.fspath(path))
        except TypeError:
            return
        if os.path.isabs(p) and os.path.realpath(p) != p:
            self.followed.append(p)

    def install(self, monkeypatch):
        def fake_open(file, *a, **k):
            self._check(file, False, None)
            return self._io_open(file, *a, **k)

        def fake_os_open(path, flags, *a, **k):
            self._check(path, bool(flags & os.O_NOFOLLOW), k.get("dir_fd"))
            return self._os_open(path, flags, *a, **k)

        monkeypatch.setattr(io, "open", fake_open)
        monkeypatch.setattr(builtins, "open", fake_open)
        monkeypatch.setattr(os, "open", fake_os_open)


def _outside(tmp_path, name, text):
    out = tmp_path.resolve() / "outside"
    out.mkdir(exist_ok=True)
    path = out / name
    path.write_text(text)
    return path


def test_a_symlinked_file_in_the_run_dir_is_never_read_and_is_reported(tmp_path, monkeypatch, capsys):
    gate, trace = _scan_gate(tmp_path, monkeypatch, "l1")
    target = _outside(tmp_path, "secret.txt", f"host file {VAL}\n")
    link = gate.run_dir / "workspaces" / "w1" / "notes.txt"
    link.parent.mkdir(parents=True)
    link.symlink_to(target)
    spy = FollowSpy()
    spy.install(monkeypatch)
    rc = gate.report(trace)
    monkeypatch.undo()
    text = "".join(capsys.readouterr())
    assert spy.followed == [], f"a symlink was followed: {spy.followed}"
    assert rc != 0 and "notes.txt" in text, "the symlinked file was not reported"
    assert target.read_text() == f"host file {VAL}\n"
    assert VAL not in text


def test_a_symlinked_parent_directory_is_never_read_through(tmp_path, monkeypatch, capsys):
    gate, trace = _scan_gate(tmp_path, monkeypatch, "l2")
    outdir = _outside(tmp_path, "inner.txt", f"host {VAL}\n").parent
    (gate.run_dir / "linkdir").symlink_to(outdir)
    spy = FollowSpy()
    spy.install(monkeypatch)
    result = gate.scrub_file(gate.run_dir / "linkdir" / "inner.txt")
    gate.report(trace)
    monkeypatch.undo()
    capsys.readouterr()
    assert spy.followed == [], f"a symlinked parent was read through: {spy.followed}"
    assert result is True, "a file behind a symlinked parent was treated as clean"
    assert (outdir / "inner.txt").read_text() == f"host {VAL}\n"


def test_scrub_file_never_falls_back_to_reading_a_link(tmp_path, monkeypatch):
    gate, _trace = _scan_gate(tmp_path, monkeypatch, "l3")
    target = _outside(tmp_path, "t.txt", f"host {VAL}\n")
    link = gate.run_dir / "plain-link"
    link.symlink_to(target)
    spy = FollowSpy()
    spy.install(monkeypatch)
    result = gate.scrub_file(link)
    monkeypatch.undo()
    assert spy.followed == [], f"scrub_file read through a link: {spy.followed}"
    assert result is True


def test_ingest_errors_does_not_follow_a_symlinked_log(tmp_path, monkeypatch, capsys):
    gate, trace = _scan_gate(tmp_path, monkeypatch, "l4")
    target = _outside(tmp_path, "w.txt", "Traceback (most recent call last)\nhost line from outside\n")
    (gate.run_dir / "worker.log").symlink_to(target)
    spy = FollowSpy()
    spy.install(monkeypatch)
    gate.report(trace)
    monkeypatch.undo()
    capsys.readouterr()
    assert spy.followed == [], f"ingest_errors followed a symlinked log: {spy.followed}"
    assert "host line from outside" not in gate.audit_log.read_text(), \
        "text from the link's target was copied into the audit log"


def test_the_digest_helper_follows_no_link(tmp_path, monkeypatch):
    common = _fresh(monkeypatch, "gate_common", "h1")
    target = tmp_path / "real.toml"
    target.write_text("a = 1\n")
    link = tmp_path / "link.toml"
    link.symlink_to(target)
    try:
        got = common.file_sha256(link)
    except OSError:
        return  # refusing a link is correct
    assert got != hashlib.sha256(target.read_bytes()).hexdigest(), "file_sha256 hashed a link's target"


def test_an_unreadable_run_dir_directory_is_not_silently_skipped(tmp_path, monkeypatch, capsys):
    gate, trace = _scan_gate(tmp_path, monkeypatch, "w1")
    hidden = gate.run_dir / "workspaces" / "hidden"
    hidden.mkdir(parents=True)
    (hidden / "leak.txt").write_text(f"carried {VAL}\n")
    hidden.chmod(0)
    try:
        rc = gate.report(trace)
    finally:
        hidden.chmod(0o700)
    text = "".join(capsys.readouterr())
    assert rc != 0, "report() passed although a directory in the run dir could not be scanned"
    assert VAL not in text
