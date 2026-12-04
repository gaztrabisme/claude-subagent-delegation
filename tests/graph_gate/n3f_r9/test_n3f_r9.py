"""N3f round 9: dict and nested shapes of key_names and config_paths (spec: SPEC.md).

Real mode stays barred; real-dispatch Gates are only constructed. The tests observe behaviour, not the registry's names."""
from __future__ import annotations

import gc
import json
import os
import sys
from pathlib import Path

import pytest

from ..n1b._util import ORCH
from ..n1b._util import load as load_script
from ..n3._common import Shim, config_text, make_gate, setup_env

SCRIPTS = ORCH.parent
KEY = "N3F9_KEY"
NEWNAME = "N3F9_NEWNAME"
KEYVAL = "n3f9-key-value-2d3e4f5a6b7c"
NEWVAL = "n3f9-new-name-value-8a9b0c1d2e"
LIT = "n3f9-literal-1a2b3c4d5e6f"
LIT2 = "n3f9-literal-added-later-6f7a8b9c0d"


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    """A fresh gate_common (empty registry), and the process GATE_CONFIG put back afterwards."""
    for name in ("gate_common", "gate_dispatch", "gate_activities", "gate_ledger"):
        monkeypatch.delitem(sys.modules, name, raising=False)
    saved = os.environ.get("GATE_CONFIG")
    os.environ.pop("GATE_CONFIG", None)
    setup_env(tmp_path, monkeypatch, {KEY: KEYVAL})
    monkeypatch.delenv(NEWNAME, raising=False)
    yield
    if saved is None:
        os.environ.pop("GATE_CONFIG", None)
    else:
        os.environ["GATE_CONFIG"] = saved


def _provider(name: str, literal: str) -> str:
    return (f'\n[providers.{name}]\ndriver = "claude"\nbase_url = "http://127.0.0.1:1"\nmodel = "m"\n'
            f'api_key = "{literal}"\n')


def _gate(tmp_path, monkeypatch, names=(KEY,), literal=None, cfg_name="g.toml"):
    """A real-dispatch Gate whose config declares `names` (the first two are lanes) and one optional literal."""
    cfg_file = tmp_path / cfg_name
    cfg_file.write_text(config_text(list(names)) + (_provider("lit", literal) if literal else ""))
    monkeypatch.setenv("SUBAGENT_CONFIG", str(cfg_file))
    holder = pytest.MonkeyPatch()
    try:
        _mod, gate = make_gate(tmp_path / "run", holder, "real", Shim(), "r9")
    finally:
        holder.undo()
    return gate, cfg_file


def _common():
    if "gate_common" not in sys.modules:
        sys.modules["gate_common"] = load_script(SCRIPTS / "gate_common.py", "gate_common")
    return sys.modules["gate_common"]


def _audit(tmp_path: Path, **fields) -> str:
    log = tmp_path / "r9-audit.jsonl"
    log.unlink(missing_ok=True)
    os.environ["GATE_AUDIT_LOG"] = str(log)
    _common().audit("note", **fields)
    return log.read_text()


def _collect():
    for _ in range(3):
        gc.collect()


def _provider_env(name: str, env: str, literal: str | None = None) -> str:
    lit = f'api_key = "{literal}"\n' if literal else ""
    return (f'\n[providers.{name}]\ndriver = "claude"\nbase_url = "http://127.0.0.1:1"\nmodel = "m"\n'
            f'api_key_env = "{env}"\n{lit}')


def _edit_registered(gate, **changes):
    """Edit the registered Gate's own config.json after setup and make it the current GATE_CONFIG."""
    path = gate.run_dir / "config.json"
    cfg = json.loads(path.read_text())
    cfg.update(changes)
    path.write_text(json.dumps(cfg))
    os.environ["GATE_CONFIG"] = str(path)
    return cfg


def _hand(tmp_path, monkeypatch, toml_text, name="h", **over):
    """A config.json no Gate registered (no digest map: the legacy shape), pointing at one toml file."""
    toml = tmp_path / f"{name}.toml"
    toml.write_text(config_text([KEY]) + toml_text)
    cfg = {"dispatch": "real", "key_names": [KEY], "config_paths": [str(toml)]}
    cfg.update(over)
    path = tmp_path / f"{name}-config.json"
    path.write_text(json.dumps(cfg))
    monkeypatch.setenv("SUBAGENT_CONFIG", str(toml))
    os.environ["GATE_CONFIG"] = str(path)
    return toml, path


def _target(kind, tmp_path, monkeypatch):
    """Return (cfg_file, edit) for a registered Gate's config or an unregistered hand-made one.
    edit(**changes) rewrites that config.json and makes it the current GATE_CONFIG."""
    if kind == "registered":
        gate, cfg_file = _gate(tmp_path, monkeypatch, literal=LIT)
        return cfg_file, lambda **ch: _edit_registered(gate, **ch)
    toml, path = _hand(tmp_path, monkeypatch, _provider("lit", LIT))

    def edit(**changes):
        cfg = json.loads(path.read_text())
        cfg.update(changes)
        path.write_text(json.dumps(cfg))
    return toml, edit


KINDS = ["registered", "unregistered"]


# ---- a dict counts its keys as the entries --------------------------------------------------------------------------


@pytest.mark.parametrize("kind", KINDS)
def test_a_dict_key_names_counts_its_keys(tmp_path, monkeypatch, kind):
    _cfg_file, edit = _target(kind, tmp_path, monkeypatch)
    edit(key_names={NEWNAME: "x"})
    monkeypatch.setenv(NEWNAME, NEWVAL)
    assert NEWVAL not in _audit(tmp_path, detail=f"x {NEWVAL}"), f"a dict key_names was dropped ({kind})"


@pytest.mark.parametrize("kind", KINDS)
def test_a_dict_config_paths_counts_its_keys(tmp_path, monkeypatch, kind):
    cfg_file, edit = _target(kind, tmp_path, monkeypatch)
    cfg_file.write_text(cfg_file.read_text() + _provider("later", LIT2))
    edit(config_paths={str(cfg_file): "x"})
    assert LIT2 not in _audit(tmp_path, detail=f"x {LIT2}"), f"a dict config_paths was dropped ({kind})"


@pytest.mark.parametrize("kind", KINDS)
def test_a_dict_config_paths_also_yields_a_key_name_in_its_file(tmp_path, monkeypatch, kind):
    cfg_file, edit = _target(kind, tmp_path, monkeypatch)
    cfg_file.write_text(cfg_file.read_text() + _provider_env("later", NEWNAME))
    edit(config_paths={str(cfg_file): "x"})
    monkeypatch.setenv(NEWNAME, NEWVAL)
    assert NEWVAL not in _audit(tmp_path, detail=f"x {NEWVAL}")


# ---- a list entry that is not a string fails closed -----------------------------------------------------------------

BAD = {"dict": {"a": "b"}, "list": ["a"]}  # only containers, which can hide strings; scalars stay skipped


def _must_refuse(tmp_path):
    log = tmp_path / "w.jsonl"
    os.environ["GATE_AUDIT_LOG"] = str(log)
    with pytest.raises(Exception):  # noqa: B017,PT011
        _common().audit("note", detail="nothing")
    assert not log.exists() or log.read_text() == "", "audit() wrote although a config entry could not be understood"


@pytest.mark.parametrize("bad", list(BAD))
@pytest.mark.parametrize("kind", KINDS)
def test_a_non_string_entry_in_key_names_stops_audit(tmp_path, monkeypatch, kind, bad):
    _cfg_file, edit = _target(kind, tmp_path, monkeypatch)
    edit(key_names=[KEY, BAD[bad]])
    _must_refuse(tmp_path)


@pytest.mark.parametrize("bad", list(BAD))
@pytest.mark.parametrize("kind", KINDS)
def test_a_non_string_entry_in_config_paths_stops_audit(tmp_path, monkeypatch, kind, bad):
    cfg_file, edit = _target(kind, tmp_path, monkeypatch)
    edit(config_paths=[str(cfg_file), BAD[bad]])
    _must_refuse(tmp_path)


@pytest.mark.parametrize("kind", KINDS)
def test_a_dict_entry_naming_the_real_file_does_not_leak_it(tmp_path, monkeypatch, kind):
    """The review's concrete input: config_paths = [{path: x}] with a new literal in that file must raise, not write."""
    cfg_file, edit = _target(kind, tmp_path, monkeypatch)
    cfg_file.write_text(cfg_file.read_text() + _provider("later", LIT2))
    edit(config_paths=[{str(cfg_file): "x"}])
    _must_refuse(tmp_path)
